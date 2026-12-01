from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from app.core.config import Settings, settings
from app.providers import gemini
from scripts import check_gemini, check_generation_api, evaluate_text_generation


def test_direct_generation_diagnostic_never_calls_provider(monkeypatch, capsys):
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("synthetic-test-key"))
    client = MagicMock()
    monkeypatch.setattr(gemini.genai, "Client", client)
    assert check_gemini.main() == 1
    client.assert_not_called()
    assert "authenticated generation endpoint" in capsys.readouterr().out


@pytest.mark.parametrize("run", [check_generation_api.check_api, evaluate_text_generation.evaluate])
def test_rollback_diagnostic_refuses_live_mode_before_opening_database(run):
    with pytest.raises(RuntimeError, match="Rollback-only diagnostics require a fake provider"):
        run(live=True)


def test_gemini_secret_is_masked():
    config = Settings(_env_file=None, database_url="sqlite://", redis_url="redis://localhost",
                      jwt_secret="test", gemini_api_key="fake-secret")
    assert "fake-secret" not in repr(config)
    assert "fake-secret" not in config.model_dump_json()
