from io import BytesIO

import pytest
from PIL import Image

from app.creative_background import (
    MAX_PROMPT_BYTES, MAX_SEED, RGB_BYTES, RGB_SIZE, BackgroundFrame, BackgroundProvider,
    BackgroundRequest, VisualPalette, VisualSubject, build_visual_prompt,
)
from app.creative_media import MAX_BYTES, SIZES, DemoImageProvider, InvalidImage, compose_creative, normalize


class FakeBackgroundProvider:
    def generate(self, request: BackgroundRequest) -> BackgroundFrame:
        palette = (180, 210, 255) if request.palette is VisualPalette.BLUE else (255, 210, 180)
        accent = bytes((request.seed % 64, *palette[1:]))
        row = accent * 128 + bytes(palette) * 384
        return BackgroundFrame(row * RGB_SIZE[1])


@pytest.fixture
def fake_background() -> BackgroundFrame:
    provider: BackgroundProvider = FakeBackgroundProvider()
    request = BackgroundRequest(VisualSubject.COFFEE, VisualPalette.AMBER, 42)
    frame = provider.generate(request)
    assert frame.size == (512, 512)
    assert len(frame.pixels) == 786_432
    assert frame == provider.generate(request)
    return frame


@pytest.fixture
def snapshot():
    return {
        "theme": "amber", "version": 2, "business_name": "Cairo Coffee (12)", "offer": "Morning roast",
        "arabic_copy": {"headline": "قهوة Cairo (12)", "description": "قهوة Cairo (١٢)، للعرض فقط."},
    }


@pytest.mark.parametrize("subject", list(VisualSubject))
@pytest.mark.parametrize("palette", list(VisualPalette))
def test_visual_prompt_is_versioned_bounded_and_compiled_from_categories(subject, palette):
    draft = build_visual_prompt(BackgroundRequest(subject, palette, 0))
    assert draft == build_visual_prompt(BackgroundRequest(subject, palette, MAX_SEED))
    assert draft.version == "visual-v1"
    assert 0 < len(draft.positive.encode("ascii") + draft.negative.encode("ascii")) <= MAX_PROMPT_BYTES
    assert ("coffee cup" in draft.positive) == (subject is VisualSubject.COFFEE)
    assert palette.value in draft.positive
    assert all(excluded in draft.negative for excluded in ("text", "logos", "watermarks", "people"))


@pytest.mark.parametrize("field,value", [
    ("subject", "coffee"), ("subject", "Private business and $99 sale"),
    ("palette", "Use a private audience's details"), ("seed", "42"), ("seed", True),
    ("seed", -1), ("seed", MAX_SEED + 1),
])
def test_background_request_rejects_non_category_text_and_invalid_seeds(field, value):
    fields = {"subject": VisualSubject.COFFEE, "palette": VisualPalette.AMBER, "seed": 42, field: value}
    with pytest.raises(ValueError) as failure:
        BackgroundRequest(**fields)
    if isinstance(value, str):
        assert value not in str(failure.value)


@pytest.mark.parametrize("pixel_type,size", [
    pytest.param(bytes, 0, id="empty"),
    pytest.param(bytes, RGB_BYTES - 1, id="short"),
    pytest.param(bytes, RGB_BYTES + 1, id="long"),
    pytest.param(bytearray, RGB_BYTES, id="mutable"),
])
def test_background_frame_rejects_invalid_payloads(pixel_type, size):
    with pytest.raises(ValueError, match="512 × 512 RGB"):
        BackgroundFrame(pixel_type(size))


@pytest.mark.parametrize("ratio", SIZES)
@pytest.mark.parametrize("locale", ["en", "ar-EG"])
def test_fake_background_composes_locale_copy_and_footer(snapshot, fake_background, locale, ratio):
    def render(plan):
        return compose_creative(plan, locale, ratio, None, background=fake_background)

    png = render(snapshot)
    assert png == render(snapshot)
    assert png != DemoImageProvider().render(snapshot, locale, ratio, None)
    assert 0 < len(png) <= MAX_BYTES
    assert normalize(png, "image/png") == (png, *SIZES[ratio])

    with Image.open(BytesIO(png)) as image:
        width, height = image.size
        assert image.format == "PNG" and image.mode == "RGB" and not image.info
        # The darkened background has no pixels above 102. This isolates application text.
        text = image.getchannel("R").point(lambda pixel: 255 if pixel > 110 else 0)
        body = text.crop((0, height // 3, width, height - 96)).getbbox()
        footer = text.crop((0, height - 96, width, height)).getbbox()
        assert body is not None and footer is not None
        if locale == "ar-EG":
            assert width - body[2] < body[0]
            assert width - footer[2] < footer[0]
        else:
            assert body[0] < width - body[2]
            assert footer[0] < width - footer[2]

    english = {**snapshot, "business_name": "Another Coffee", "offer": "Evening roast"}
    arabic = {**snapshot, "arabic_copy": {"headline": "قهوة المقهى", "description": "تحميص المساء."}}
    assert (png == render(english)) == (locale == "ar-EG")
    assert (png == render(arabic)) == (locale == "en")


def test_fake_background_preserves_the_arabic_copy_requirement(snapshot, fake_background):
    with pytest.raises(InvalidImage):
        compose_creative({**snapshot, "arabic_copy": None}, "ar-EG", "1:1", None, background=fake_background)
