"""Local health check. No campaign, generation, database or model loading."""

from app.providers.ollama import DIGEST, MODEL, OllamaTextProvider
from app.providers.text import GenerationError


if __name__ == "__main__":
    try:
        OllamaTextProvider(5).check_health()
    except GenerationError as exc:
        raise SystemExit(exc.detail) from None
    print(f"Loopback Ollama ready. {MODEL} Q4_K_M {DIGEST}")
