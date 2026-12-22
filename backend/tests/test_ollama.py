import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.api.dependencies.text import get_text_provider
from app.core.config import settings
from app.providers import ollama
from app.providers.text import GenerationError
from app.schemas.generation import MarketingTextPackage
from test_marketing_integration import test_engine  # Reuse disposable, migrated SQLite/PostgreSQL.


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(ollama, "_loopback_only", lambda: True)
    monkeypatch.setattr(ollama, "_free_mib", lambda: 5000)
    data = SimpleNamespace(
        digest=ollama.DIGEST, calls=[], ps=[[]], requests=[], timeout=False,
        marker=tmp_path / ".marketpilot-stage3b" / "gpu.hold",
        drafts={
            lang: dict.fromkeys(MarketingTextPackage.model_fields, phrase)
            for lang, phrase in [("english", "Try the rolls"), ("arabic", "جرب الرولز")]
        },
    )

    async def handle(request):
        assert request.url.host == "127.0.0.1" and request.url.port == 11434
        path = request.url.path
        data.calls.append(path)
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{
                "name": ollama.MODEL, "digest": data.digest, "details": {"quantization_level": "Q4_K_M"},
            }]})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": data.ps.pop(0) if len(data.ps) > 1 else data.ps[0]})
        assert path == "/api/chat" and request.method == "POST"
        assert data.marker.exists()
        data.requests.append(json.loads(request.content))
        if data.timeout:
            await asyncio.sleep(1)
        return httpx.Response(200, json={
            "model": ollama.MODEL, "done": True, "done_reason": "stop", "total_duration": 123000000,
            "message": {"role": "assistant", "content": json.dumps(data.drafts)},
            "prompt_eval_count": 42, "eval_count": 100,
        })

    monkeypatch.setattr(ollama, "_client", lambda: httpx.AsyncClient(
        base_url=ollama.URL, transport=httpx.MockTransport(handle),
    ))
    return data


@pytest.mark.parametrize("language", ["english", "arabic", "both"])
def test_local_dispatch_persistence_and_review(client, server, language):
    path = _campaign(client, "Shop", "Cinnamon rolls | رولز بالقرفة", "Families", language)
    if language != "both":
        server.drafts = {language: server.drafts[language]}
    server.ps = [[], [{"name": ollama.MODEL}], []]
    response = client.post(path + "/generate-text", json={"audience": "Weekend visitors"})
    assert response.status_code == 201
    assert server.calls == ["/api/tags", "/api/ps", "/api/chat", "/api/ps", "/api/ps"]
    assert not server.marker.exists()
    body, = server.requests
    assert body["keep_alive"] == 0 and not body["stream"] and not body["think"]
    assert body["model"] == ollama.MODEL and set(body["format"]["required"]) == set(server.drafts)
    assert json.loads(body["messages"][1]["content"])["audience"] == "Weekend visitors"
    assert json.loads(body["messages"][1]["content"])["offer_summary"] == {
        "english": "Cinnamon rolls", "arabic": "رولز بالقرفة",
    }
    assert "824.17" not in json.dumps(body)
    rows = response.json()["contents"]
    assert {row["language"] for row in rows} == set(server.drafts)
    for row in rows:
        assert row["review_status"] == "draft" and row["source_references"] == []
        assert row["input_snapshot"]["offer_summary"] == "Cinnamon rolls | رولز بالقرفة"
        assert row["content"] == server.drafts[row["language"]]
        metrics = row["input_snapshot"]["inference"]
        assert metrics["prompt_tokens"] == 42 and metrics["output_tokens"] == 100
        assert metrics["free_mib_after"] == 5000 and metrics["ollama_ms"] == 123
    url = "/api/v1/contents/" + str(rows[0]["id"])
    assert client.patch(url, json={"review_status": "approved"}).status_code == 200
    edited = client.patch(url, json={"content": {"headline": "Edited"}}).json()
    assert edited["review_status"] == "draft"
    assert edited["content"]["strategy"] == rows[0]["content"]["strategy"]
    assert client.get(url).json()["content"]["headline"] == "Edited"


@pytest.mark.parametrize("reason", ["missing", "extra", "wrong_script", "claim", "health", "credential"])
def test_invalid_output_is_atomic_and_redacted(client, server, reason):
    path = _campaign(client, "Shop", "Rolls", "Families")
    if reason == "missing":
        del server.drafts["english"]["video_script"]
    elif reason == "extra":
        server.drafts["english"]["unexpected"] = "private-marker"
    elif reason == "wrong_script":
        server.drafts["arabic"]["social_caption"] = "English only"
    else:
        server.drafts["english"]["image_prompt"] = {
            "claim": "50% off", "health": "Healthy rolls",
            "credential": "Authorization: Bearer " + "x" * 32,
        }[reason] + " private-marker"
    response = client.post(path + "/generate-text", json={})
    assert response.status_code == 502 and "private-marker" not in response.text
    assert client.get(path + "/contents").json() == []
    assert len(server.requests) == 1 and not server.marker.exists()


def test_fail_closed_selection_and_health(monkeypatch, server):
    assert get_text_provider(SimpleNamespace(campaign_type=None, domain="marketing")).provider_name == "gemini"
    local = get_text_provider(SimpleNamespace(campaign_type="marketing"))
    local.check_health()
    assert server.calls == ["/api/tags"]
    server.digest = "0" * 64
    with pytest.raises(GenerationError, match="Pinned"):
        local.generate("instructions", "{}", {"english"})
    monkeypatch.setattr(ollama, "_loopback_only", lambda: False)
    with pytest.raises(GenerationError, match="loopback"):
        local.check_health()
    assert not server.requests and not server.marker.exists()


def test_disabled_provider_never_falls_back(client, server, monkeypatch):
    monkeypatch.setattr(settings, "marketing_text_provider", "disabled")
    path = _campaign(client, "Shop", "Rolls", "Families")
    assert client.post(path + "/generate-text", json={}).status_code == 503
    assert server.calls == []


def test_missing_model_never_falls_back(client, server):
    server.digest = "0" * 64
    path = _campaign(client, "Shop", "Rolls", "Families")
    assert client.post(path + "/generate-text", json={}).status_code == 503
    assert server.calls == ["/api/tags"] and not server.marker.exists()
    assert client.get(path + "/contents").json() == []


def test_visual_and_text_share_exclusive_slot(monkeypatch, server):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from local_ai_linux.supervisor import gpu_hold

    with gpu_hold("visual", "engine", "container", [True]):
        with pytest.raises(GenerationError, match="reserved"):
            ollama.OllamaTextProvider(1).generate("instructions", "{}", {"english"})
        assert server.marker.exists()
    with ollama._gpu_slot(ollama._Attempt()):
        with pytest.raises(FileExistsError), gpu_hold("visual", "engine", "container", [True]):
            pytest.fail("Concurrent visual work")
    ollama.require_visual_gpu_idle()
    server.ps = [[{"name": ollama.MODEL}]]
    with pytest.raises(GenerationError):
        ollama.require_visual_gpu_idle()
    with pytest.raises(GenerationError, match="busy"):
        ollama.OllamaTextProvider(1).generate("instructions", "{}", {"english"})
    assert not server.requests and not server.marker.exists()


@pytest.mark.parametrize("stuck", ["chat", "unload"])
def test_uncertain_completion_retains_slot(server, stuck):
    server.timeout = stuck == "chat"
    if stuck == "unload":
        server.ps = [[], [{"name": ollama.MODEL}]]
    with pytest.raises(GenerationError) as error:
        ollama.OllamaTextProvider(0.1).generate("instructions", "{}", {"arabic", "english"})
    assert error.value.status_code == 504 and not error.value.provider_finished
    assert server.marker.exists() and len(server.requests) == 1


def _campaign(client, name, offer, audience, language="both"):
    response = client.post("/api/v1/campaigns", json={
        "campaign_type": "marketing", "business_name": name, "title": name,
        "objective": "Encourage customers to visit the shop and ask about the offer.",
        "offer_summary": offer, "target_audience": audience, "channels": ["social"],
        "language": language, "budget": {"amount": "824.17", "currency": "EGP"},
    })
    assert response.status_code == 201
    return "/api/v1/campaigns/" + str(response.json()["id"])


@pytest.mark.skipif(os.environ.get("MARKETPILOT_TEST_OLLAMA") != "1", reason="Local Qwen opt-in only")
@pytest.mark.parametrize("name,offer,audience,english,arabic", [
    ("Nile Bakery", "Box of cinnamon rolls for weekend pickup | علبة رولز بالقرفة للاستلام آخر الأسبوع",
     "Families in Cairo", "cinnamon", "قرف"),
    ("Garden Restaurant", "Grilled chicken with rice at lunch | فراخ مشوية مع رز للغدا",
     "Office workers nearby", "chicken", "فراخ"),
    ("Palm Clothing", "Blue cotton shirts in store | قمصان قطن زرقا في المحل",
     "Young adults in Cairo", "shirt", "قمص"),
    ("Sun Retail", "Green ceramic mugs | مجات سيراميك خضرا",
     "Shoppers looking for gifts", "mug", "سيراميك"),
])
def test_local_campaign(client, name, offer, audience, english, arabic):
    path = _campaign(client, name, offer, audience)
    response = client.post(path + "/generate-text", json={})
    assert response.status_code == 201, response.json().get("detail")
    rows = response.json()["contents"]
    assert {row["language"] for row in rows} == {"english", "arabic"}
    assert len(client.get(path + "/contents").json()) == 2
    for row in rows:
        assert row["provider"] == "ollama" and row["model"] == ollama.MODEL
        assert row["review_status"] == "draft"
        assert "824.17" not in json.dumps(row)
        assert row["input_snapshot"]["inference"]["digest"] == ollama.DIGEST
        package = MarketingTextPackage.model_validate(row["content"])
        print(name, row["language"], package.social_caption, package.image_prompt)
        term = arabic if row["language"] == "arabic" else english
        assert term in (package.headline + " " + package.social_caption).lower()
    print(rows[0]["input_snapshot"]["inference"])
