import json
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from pydantic import SecretStr
from google.genai import _api_client, models
from google.genai._api_client import retry_args
from tenacity import RetryCallState, Retrying

from app.core.config import GeminiCostBound, settings
from app.providers import gemini
from app.providers.text import GenerationError


REAL_SDK_CLIENT = gemini.genai.Client


def package():
    return {field: "Buckle up." for field in gemini.TextPackage.model_fields}


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("fake-test-key"))
    monkeypatch.setattr(settings, "gemini_cost_bound", GeminiCostBound(
        model=settings.gemini_model, max_billable_input_tokens=500_000, max_billable_output_tokens=6000,
        input_microusd_per_million_tokens=123_457, output_microusd_per_million_tokens=1_000_001,
        fixed_microusd_per_call=3,
    ))
    factory = MagicMock()
    monkeypatch.setattr(gemini.genai, "Client", factory)
    return factory, factory.return_value.__enter__.return_value


@pytest.fixture
def admitted_sdk(sdk, monkeypatch):
    # Exercise the dormant adapter after the cost gate using only offline transports.
    monkeypatch.setattr(gemini.GeminiTextProvider, "max_charge_microusd", lambda _: 1)
    return sdk


@pytest.mark.parametrize("languages", [{"arabic"}, {"english"}, {"arabic", "english"}])
def test_sdk_request_contract(admitted_sdk, languages):
    factory, client = admitted_sdk
    client.models.generate_content.return_value = SimpleNamespace(
        candidates=[SimpleNamespace(finish_reason="STOP")], text=json.dumps({language: package() for language in languages}),
    )
    provider = gemini.GeminiTextProvider()
    result = provider.generate("fixed instructions", '{"audience":"Drivers"}', languages)
    assert set(result) == languages
    request = client.models.generate_content.call_args.kwargs
    assert set(request["config"].response_json_schema["required"]) == languages
    assert request["config"].system_instruction == "fixed instructions"
    assert request["config"].response_mime_type == "application/json"
    assert request["config"].thinking_config.thinking_level == "LOW"
    http_options = factory.call_args.kwargs["http_options"]
    assert http_options.retry_options.attempts == 1
    assert retry_args(http_options.retry_options)["stop"](RetryCallState(Retrying(), None, (), {}))
    assert http_options.client_args["follow_redirects"] is False
    assert http_options.client_args["trust_env"] is False
    assert len(http_options.client_args["event_hooks"]["request"]) == 1
    assert request["config"].candidate_count == 1
    assert request["config"].max_output_tokens == gemini.MAX_OUTPUT_TOKENS
    assert request["config"].automatic_continuation is False
    assert request["config"].automatic_function_calling.disable is True
    client.models.generate_content.assert_called_once()


@pytest.mark.parametrize("output", ["not json", "{}", '{"arabic": {}}'])
def test_malformed_provider_output(admitted_sdk, output):
    _, client = admitted_sdk
    client.models.generate_content.return_value = SimpleNamespace(candidates=[SimpleNamespace(finish_reason="STOP")], text=output)
    with pytest.raises(GenerationError) as error:
        gemini.GeminiTextProvider().generate("rules", "data", {"arabic", "english"})
    assert error.value.status_code == 502
    assert error.value.provider_finished


def test_incomplete_response(admitted_sdk):
    _, client = admitted_sdk
    client.models.generate_content.return_value = SimpleNamespace(candidates=[], text=None)
    with pytest.raises(GenerationError) as error:
        gemini.GeminiTextProvider().generate("rules", "data", {"arabic"})
    assert error.value.status_code == 502


@pytest.mark.parametrize("status,expected", [(401, 503), (403, 503), (404, 503), (429, 503), (503, 503), (504, 504)])
def test_sanitized_provider_errors(admitted_sdk, status, expected, caplog):
    _, client = admitted_sdk
    error = RuntimeError("private-key-response-body")
    error.status_code = status
    client.models.generate_content.side_effect = error
    with pytest.raises(GenerationError) as caught:
        gemini.GeminiTextProvider().generate("rules", "data", {"arabic"})
    assert caught.value.status_code == expected
    assert "private-key" not in caught.value.detail
    assert "private-key" not in caplog.text


def test_timeout(admitted_sdk):
    _, client = admitted_sdk
    client.models.generate_content.side_effect = httpx.ReadTimeout("private-message")
    with pytest.raises(GenerationError) as error:
        gemini.GeminiTextProvider().generate("rules", "data", {"english"})
    assert error.value.status_code == 504
    assert not error.value.provider_finished


def test_truncated_content_is_not_accepted(admitted_sdk):
    _, client = admitted_sdk
    client.models.generate_content.return_value = SimpleNamespace(
        candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")],
        text=json.dumps({"english": package()}),
    )
    with pytest.raises(GenerationError) as error:
        gemini.GeminiTextProvider().generate("rules", "data", {"english"})
    assert error.value.status_code == 502


@pytest.mark.parametrize("changes", [
    None, {}, {"model": "other-model"}, {"max_billable_output_tokens": 2999},
    {"max_billable_input_tokens": 1}, {"input_microusd_per_million_tokens": 1},
])
def test_unverified_cost_bound_never_creates_sdk_client(sdk, monkeypatch, changes):
    factory, _ = sdk
    bound = settings.gemini_cost_bound
    monkeypatch.setattr(settings, "gemini_cost_bound", bound.model_copy(update=changes) if changes is not None else None)
    with pytest.raises(GenerationError, match="Generation cost bound is unavailable"):
        gemini.GeminiTextProvider().generate("Repeated system instructions. " * 150, "Campaign data " * 300, {"english", "arabic"})
    factory.assert_not_called()


@pytest.mark.parametrize(("outcome", "status"), [
    ("stop", None), ("continuation", 502), ("unavailable", 503),
    ("rate-limited", 503), ("redirect", 503), ("timeout", 504), ("broken-body", 503),
    ("forced-continuation", 503),
])
def test_pinned_sdk_sends_one_http_post(admitted_sdk, monkeypatch, outcome, status, caplog):
    assert version("google-genai") == "2.30.1"
    sync_client, async_client = _api_client.SyncHttpxClient, _api_client.AsyncHttpxClient
    requests = []
    marker = "private-simulated-provider-error"
    languages = {"arabic", "english"}

    class BrokenBody(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"candidates": ['
            raise httpx.ReadError(marker)

    def handle(request):
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.method == "POST"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            if outcome in {"unavailable", "rate-limited"}:
                code = 503 if outcome == "unavailable" else 429
                return httpx.Response(code, json={"error": {"code": code, "message": marker}})
            if outcome == "redirect":
                return httpx.Response(307, headers={"Location": "https://blocked.invalid"})
            if outcome == "timeout":
                raise httpx.ReadTimeout(marker)
            if outcome == "broken-body":
                return httpx.Response(200, stream=BrokenBody())
        candidate = {
            "content": {"role": "model", "parts": [{"text": json.dumps({lang: package() for lang in languages})}]},
            "finishReason": "STOP",
        }
        if outcome in {"continuation", "forced-continuation"} and len(requests) == 1:
            candidate.update(finishReason="CONTINUATION", continuationToken="c3ludGhldGlj", content={
                "role": "model", "parts": [{"text": "Partial draft"}],
            })
        return httpx.Response(200, json={"candidates": [candidate]})

    def block_async(request):
        raise AssertionError("Unexpected asynchronous SDK request")

    monkeypatch.setattr(_api_client, "SyncHttpxClient",
                        lambda **kwargs: sync_client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setattr(_api_client, "AsyncHttpxClient",
                        lambda **kwargs: async_client(transport=httpx.MockTransport(block_async), **kwargs))
    monkeypatch.setattr(gemini.genai, "Client", REAL_SDK_CLIENT)
    if outcome == "forced-continuation":
        actual_generate = models.Models.generate_content

        def force_second_send(self, *, config, **kwargs):
            return actual_generate(self, config=config.model_copy(update={"automatic_continuation": True}), **kwargs)

        monkeypatch.setattr(models.Models, "generate_content", force_second_send)
    provider = gemini.GeminiTextProvider()
    if status is None:
        assert set(provider.generate("Full system instructions", '{"audience":"Drivers"}', languages)) == languages
    else:
        with pytest.raises(GenerationError) as error:
            provider.generate("Full system instructions", '{"audience":"Drivers"}', languages)
        assert len(requests) == 1
        assert error.value.status_code == status
        assert marker not in error.value.detail + caplog.text
        if outcome == "forced-continuation":
            assert error.value.detail == "Gemini request exceeded the allowed send limit"
            assert not error.value.provider_finished
    body, = requests
    assert body["systemInstruction"]["parts"][0]["text"] == "Full system instructions"
    assert body["contents"][0]["parts"][0]["text"] == '{"audience":"Drivers"}'
    config = body["generationConfig"]
    assert config["maxOutputTokens"] == 3000 and config["candidateCount"] == 1
    assert set(config["responseJsonSchema"]["required"]) == languages
    assert config["thinkingConfig"] == {"thinking_level": "LOW"}
    assert "tools" not in body and "continuationToken" not in body
