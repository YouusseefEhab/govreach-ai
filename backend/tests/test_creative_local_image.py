from time import monotonic
from uuid import uuid4

from pydantic import ValidationError
import pytest

from app.core.config import Settings
from app import creative_local_image
from app.creative_background import BackgroundRequest, VisualPalette, VisualSubject
from app.creative_local_image import (
    LocalImageCanceled, LocalImageFailed, LocalImageUnavailable, profile_digest, render_fake, verified_profile,
)


@pytest.fixture
def config(tmp_path):
    return {
        "_env_file": None, "app_env": "development", "app_debug": False, "auth_trusted_origin": "https://127.0.0.1:8443",
        "database_url": "postgresql+psycopg://example@127.0.0.1:5432/marketpilot_creative_demo",
        "creative_demo_enabled": True, "creative_storage_root": tmp_path, "creative_image_backend": "local_fake",
        "creative_local_image_business_id": uuid4(), "creative_local_image_profile": profile_digest(),
    }


@pytest.mark.parametrize("override", [
    {"app_env": "pilot"}, {"app_debug": True}, {"auth_registration_enabled": True},
    {"auth_trusted_origin": "https://127.0.0.1:8444"},
    {"auth_mail_transport": "smtp"}, {"gemini_api_key": "test only"}, {"creative_demo_enabled": False},
    {"database_url": "postgresql+psycopg://example@127.0.0.1:5432/govreach"},
    {"database_url": "postgresql+psycopg://example@remote.example:5432/marketpilot_creative_demo"},
    {"database_url": "postgresql+psycopg://example@127.0.0.1:5432/marketpilot_creative_demo?hostaddr=10.0.0.1"},
])
def test_local_mode_refuses_non_demo_settings(config, override):
    with pytest.raises(ValidationError, match="exact closed local creative demo"):
        Settings(**{**config, **override})


def test_local_profile_verifies_pins_and_actual_runtime(config, monkeypatch):
    assert Settings(_env_file=None, database_url="sqlite://").creative_image_backend == "pillow"
    assert verified_profile(Settings(**config)) == profile_digest()
    with pytest.raises(LocalImageUnavailable):
        verified_profile(Settings(**{**config, "creative_local_image_profile": "0" * 64}))
    with monkeypatch.context() as patch:
        patch.setattr(creative_local_image, "ARTIFACTS", (("creative_fake_runtime.py", "0" * 64),))
        with pytest.raises(LocalImageUnavailable, match="integrity check"):
            verified_profile(Settings(**{**config, "creative_local_image_profile": profile_digest()}))
    request = BackgroundRequest(VisualSubject.ABSTRACT, VisualPalette.AMBER, 24)
    first = render_fake(request, lambda: True, monotonic() + 4)
    assert first == render_fake(request, lambda: True, monotonic() + 4)
    assert first.size == (512, 512)
    with pytest.raises(LocalImageCanceled):
        render_fake(request, lambda: False, monotonic() + 4)
    polling = iter((True, False))
    with pytest.raises(LocalImageCanceled):
        render_fake(request, lambda: next(polling), monotonic() + 4)
    with pytest.raises(LocalImageFailed) as timeout:
        render_fake(request, lambda: True, monotonic() - 1)
    assert timeout.value.timed_out
