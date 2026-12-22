from fastapi import HTTPException

from app.api.dependencies.tenant import EditableCampaign
from app.core.config import settings
from app.providers.gemini import GeminiTextProvider
from app.providers.ollama import OllamaTextProvider
from app.providers.text import TextProvider


def get_text_provider(campaign: EditableCampaign) -> TextProvider:
    """Selection is server-only. No error or timeout ever switches providers."""
    if campaign.campaign_type != "marketing":
        return GeminiTextProvider()  # Legacy traffic-safety path retains its closed cost gate.
    if settings.app_env == "development":
        if settings.marketing_text_provider == "ollama":
            return OllamaTextProvider(settings.ollama_timeout_seconds)
        if settings.marketing_text_provider == "gemini":
            return GeminiTextProvider()  # Still requires an independently verified cost bound.
    raise HTTPException(503, "Marketing text generation is disabled")
