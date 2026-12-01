import logging

import httpx
from google import genai
from google.genai import types
from pydantic import ConfigDict, ValidationError, create_model

from app.core.config import settings
from app.providers.text import GenerationError
from app.schemas.generation import OutputLanguage, TextPackage

logger = logging.getLogger(__name__)
MAX_OUTPUT_TOKENS = 3000


class GeminiTextProvider:
    provider_name = "gemini"

    def __init__(self):
        self.model = settings.gemini_model
        self.timeout = settings.gemini_timeout_seconds

    def max_charge_microusd(self) -> int:
        key = settings.gemini_api_key.get_secret_value().strip()
        if not key or key in {"your_key_here", "YOUR_API_KEY"}:
            raise GenerationError(503, "Gemini is not configured", provider_finished=True)
        # Operator settings cannot establish a full-request billing ceiling, including
        # schema overhead, model-specific thinking and the applicable rates.
        raise GenerationError(503, "Generation cost bound is unavailable", provider_finished=True)

    def generate(
        self, system_instruction: str, input_data: str, languages: set[OutputLanguage],
    ) -> dict[OutputLanguage, TextPackage]:
        self.max_charge_microusd()
        key = settings.gemini_api_key.get_secret_value().strip()
        # Required fields match the campaign: never accept a partial bilingual result.
        output_schema = create_model(
            "GeminiTextPackages", __config__=ConfigDict(extra="forbid"),
            **{language: (TextPackage, ...) for language in sorted(languages)},
        )
        sent = False

        def allow_one_post(request: httpx.Request) -> None:
            nonlocal sent
            if (sent or request.method != "POST" or request.url.host != "generativelanguage.googleapis.com"
                    or not request.url.path.endswith(":generateContent")):
                raise GenerationError(503, "Gemini request exceeded the allowed send limit")
            sent = True

        provider_finished = False
        try:
            with genai.Client(
                api_key=key,
                vertexai=False,
                http_options=types.HttpOptions(
                    base_url="https://generativelanguage.googleapis.com/",
                    timeout=int(self.timeout * 1000),
                    retry_options=types.HttpRetryOptions(attempts=1),
                    client_args={
                        "follow_redirects": False, "trust_env": False,
                        "event_hooks": {"request": [allow_one_post]},
                    },
                ),
            ) as client:
                response = client.models.generate_content(
                    model=self.model,
                    contents=input_data,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        max_output_tokens=MAX_OUTPUT_TOKENS,
                        candidate_count=1,
                        automatic_continuation=False,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                        response_mime_type="application/json",
                        response_json_schema=output_schema.model_json_schema(),
                        thinking_config=types.ThinkingConfig(thinking_level="low"),
                    ),
                )
                provider_finished = True
            if (not response.candidates or response.candidates[0].finish_reason != "STOP"
                    or not response.text):
                raise GenerationError(502, "Gemini returned incomplete content", provider_finished=True)
            parsed = output_schema.model_validate_json(response.text)
            return {language: getattr(parsed, language) for language in sorted(languages)}
        except GenerationError:
            raise
        except ValidationError:
            raise GenerationError(502, "Gemini returned invalid content", provider_finished=provider_finished) from None
        except (TimeoutError, httpx.TimeoutException):
            raise GenerationError(504, "Gemini request timed out") from None
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if not isinstance(status, int):
                status = getattr(exc, "code", None)
            logger.warning(
                "Gemini request failed: exception=%s, http_status=%s",
                type(exc).__name__, status if isinstance(status, int) else "unknown",
            )
            if status == 429:
                raise GenerationError(
                    503, "Gemini quota or rate limit reached; try again later", provider_finished=True,
                ) from None
            if status in {408, 504}:
                raise GenerationError(504, "Gemini request timed out") from None
            if status in {401, 403, 404}:
                raise GenerationError(
                    503, "Gemini credentials or model access need checking", provider_finished=True,
                ) from None
            raise GenerationError(503, "Gemini is unavailable; try again later") from None


def get_text_provider() -> GeminiTextProvider:
    """FastAPI dependency; replace with a fake provider in tests."""
    return GeminiTextProvider()
