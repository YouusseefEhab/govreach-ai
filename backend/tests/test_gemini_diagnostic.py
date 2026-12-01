from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from app.core.config import Settings, settings
from app.providers import gemini
from scripts import check_gemini, check_gemini_models, check_generation_api, evaluate_text_generation


def test_direct_generation_diagnostic_never_calls_provider(monkeypatch, capsys):
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("synthetic-test-key"))
    client = MagicMock()
    monkeypatch.setattr(gemini.genai, "Client", client)
    assert check_gemini.main() == 1
    client.assert_not_called()
    assert "authenticated generation endpoint" in capsys.readouterr().out


def test_model_availability_diagnostic_stays_offline(monkeypatch, capsys):
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("synthetic-test-key"))
    assert check_gemini_models.main() == 1
    assert "diagnostics are disabled" in capsys.readouterr().out


@pytest.mark.parametrize("run", [check_generation_api.check_api, evaluate_text_generation.evaluate])
def test_rollback_diagnostic_refuses_live_mode_before_opening_database(run):
    with pytest.raises(RuntimeError, match="Rollback-only diagnostics require a fake provider"):
        run(live=True)


@pytest.mark.parametrize("run", [check_generation_api.check_api, evaluate_text_generation.evaluate])
def test_diagnostics_require_separate_database_configuration(run, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://dev@127.0.0.1:5432/govreach")
    monkeypatch.delenv("MARKETPILOT_TEST_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="Set MARKETPILOT_TEST_DATABASE_URL"):
        run()
    monkeypatch.setenv("MARKETPILOT_TEST_DATABASE_URL", "postgresql+psycopg://dev@127.0.0.1:5432/govreach")
    with pytest.raises(ValueError, match="marketpilot_integration_test"):
        run()


def test_gemini_secret_is_masked():
    config = Settings(_env_file=None, database_url="sqlite://", gemini_api_key="fake-secret")
    assert "fake-secret" not in repr(config)
    assert "fake-secret" not in config.model_dump_json()
