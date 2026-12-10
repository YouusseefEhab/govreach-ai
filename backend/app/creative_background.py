"""Local background contract. Campaign copy stays with the creative compositor."""

from dataclasses import dataclass
from enum import Enum
from typing import ClassVar, Protocol


RGB_SIZE = (512, 512)
RGB_BYTES = RGB_SIZE[0] * RGB_SIZE[1] * 3
MAX_SEED = (1 << 63) - 1
PROMPT_VERSION = "visual-v1"
MAX_PROMPT_BYTES = 384


class VisualSubject(Enum):
    ABSTRACT = "abstract"
    COFFEE = "coffee"


class VisualPalette(Enum):
    BLUE = "blue"
    AMBER = "amber"


@dataclass(frozen=True, slots=True)
class BackgroundRequest:
    subject: VisualSubject
    palette: VisualPalette
    seed: int

    def __post_init__(self):
        if not isinstance(self.subject, VisualSubject) or not isinstance(self.palette, VisualPalette):
            raise ValueError("Use an approved visual subject and palette")
        if type(self.seed) is not int or not 0 <= self.seed <= MAX_SEED:
            raise ValueError("Background seed is out of range")


@dataclass(frozen=True, slots=True)
class BackgroundFrame:
    """Exactly one unencoded, row-major 512 × 512 RGB image."""

    size: ClassVar[tuple[int, int]] = RGB_SIZE
    pixels: bytes

    def __post_init__(self):
        if type(self.pixels) is not bytes or len(self.pixels) != RGB_BYTES:
            raise ValueError("Expected a 512 × 512 RGB background")


class BackgroundProvider(Protocol):
    def generate(self, request: BackgroundRequest) -> BackgroundFrame: ...


@dataclass(frozen=True, slots=True)
class VisualPrompt:
    version: str
    positive: str
    negative: str


def build_visual_prompt(request: BackgroundRequest) -> VisualPrompt:
    """Compile approved visual categories without inspecting campaign text."""
    subject = {
        VisualSubject.ABSTRACT: "abstract still life with simple geometric forms",
        VisualSubject.COFFEE: "generic ceramic coffee cup on a cafe table",
    }[request.subject]
    palette = {
        VisualPalette.BLUE: "muted cool blue palette",
        VisualPalette.AMBER: "muted warm amber palette",
    }[request.palette]
    positive = f"Background only, {subject}, {palette}, soft lighting, open space for an overlay, without lettering or logos."
    negative = "text, letters, numerals, labels, logos, trademarks, watermarks, people"
    if len(positive.encode("ascii")) + len(negative.encode("ascii")) > MAX_PROMPT_BYTES:
        raise ValueError("Visual prompt exceeds the byte limit")
    return VisualPrompt(PROMPT_VERSION, positive, negative)
