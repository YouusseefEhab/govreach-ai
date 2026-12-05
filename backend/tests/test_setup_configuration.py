from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import subprocess
from types import SimpleNamespace

from sqlalchemy.engine import make_url

from app.core.config import PROJECT_ROOT, Settings
from scripts import provision_local_owner


def test_copied_development_template_parses_without_legacy_settings(monkeypatch, tmp_path):
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    target = tmp_path / ".env"
    target.write_bytes((PROJECT_ROOT / ".env.example").read_bytes())
    config = Settings(_env_file=target)
    url = make_url(config.database_url)
    assert (url.drivername, url.host, url.port, url.database) == (
        "postgresql+psycopg", "127.0.0.1", 5432, "govreach",
    )
    assert config.auth_trusted_origin == "https://127.0.0.1:8443"
    assert not config.auth_registration_enabled
    assert config.auth_smtp is None and not config.auth_pilot_emails
    assert not config.gemini_api_key.get_secret_value() and config.gemini_cost_bound is None
    assert {"redis_url", "jwt_secret", "openai_api_key"}.isdisjoint(Settings.model_fields)


def test_local_owner_provisioning_refuses_other_targets_before_prompting(monkeypatch):
    def no_prompt(*args):
        raise AssertionError("Unsafe target reached the account prompt")

    monkeypatch.setattr("builtins.input", no_prompt)
    monkeypatch.setattr(provision_local_owner.settings, "auth_trusted_origin", provision_local_owner.DEV_ORIGIN)
    for url in ("sqlite://", "postgresql+psycopg://u@remote.test:5432/govreach",
                "postgresql+psycopg://u@127.0.0.1:5432/marketpilot_integration_test"):
        monkeypatch.setattr(provision_local_owner.settings, "database_url", url)
        assert provision_local_owner.main() == 1


def test_git_ignores_local_environment_and_private_artifacts():
    paths = (
        ".env", "frontend/.env.local", ".envrc", ".certs/loopback.crt", "local.key", "local.crt",
        "personal.pfx", "database.pgdump", "database.backup.sql", "db-backups/raw.sql",
        "secrets/provider.json", "provider.secret.json", "client_secret_local.json",
        "service-account.json", "pgpass.conf", "data/tmp/evaluation-runs/run.json",
    )
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "-z", "--stdin"], cwd=Path(PROJECT_ROOT),
        input=("\0".join(paths) + "\0").encode(), capture_output=True, check=True,
    )
    assert set(ignored.stdout.decode().rstrip("\0").split("\0")) == set(paths)


def test_repository_guard_rejects_private_git_candidates_without_reading_them(monkeypatch, tmp_path, capsys):
    spec = spec_from_file_location("repository_guard", PROJECT_ROOT / "scripts" / "check_repository.py")
    guard = module_from_spec(spec)
    spec.loader.exec_module(guard)
    files = ["frontend/.env.local", "loopback.key", "db-backups/raw.sql", "service-account.json"]
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(guard.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout=("\0".join(files) + "\0").encode(),
    ))

    def unexpected_read(path):
        raise AssertionError("Excluded file was read")

    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    assert guard.main() == 1
    assert set(capsys.readouterr().out.splitlines()) == {f"{name}: excluded local file" for name in files}


def test_repository_guard_detects_mail_keyring_under_ordinary_filename(monkeypatch, tmp_path, capsys):
    from base64 import urlsafe_b64encode
    import json

    spec = spec_from_file_location("repository_guard", PROJECT_ROOT / "scripts" / "check_repository.py")
    guard = module_from_spec(spec)
    spec.loader.exec_module(guard)
    scheme = {"active": "v1", "keys": {"v1": "<placeholder>"}}
    (tmp_path / "example.json").write_text(json.dumps(scheme), encoding="ascii")
    scheme["keys"]["v1"] = urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
    (tmp_path / "ordinary.json").write_text(json.dumps(scheme), encoding="ascii")
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(guard.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout=b"example.json\x00ordinary.json\x00",
    ))
    assert guard.main() == 1
    assert capsys.readouterr().out.strip() == "ordinary.json: possible credential; value suppressed"
