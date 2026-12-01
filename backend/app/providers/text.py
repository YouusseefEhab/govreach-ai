from typing import Protocol

from app.schemas.generation import OutputLanguage, TextPackage


class GenerationError(Exception):
    """Safe client-facing error, without provider bodies or credentials."""

    def __init__(
        self, status_code: int, detail: str, *, provider_finished: bool = False, retry_after: int | None = None,
    ):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.provider_finished = provider_finished
        self.retry_after = retry_after


class TextProvider(Protocol):
    provider_name: str
    model: str

    def max_charge_microusd(self) -> int:
        """Return the conservative charge for one attempt, or raise if no bound is configured."""
        ...

    def generate(
        self, system_instruction: str, input_data: str, languages: set[OutputLanguage],
    ) -> dict[OutputLanguage, TextPackage]: ...
