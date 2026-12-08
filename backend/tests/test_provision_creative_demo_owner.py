from getpass import GetPassWarning
from secrets import token_urlsafe
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
import warnings

import pytest
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core import config
from app.core.recovery_guard import HOLD_PREFIX, PILOT_SCHEMA_REVISION
from app.core.security import verify_password
from scripts import provision_creative_demo_owner as demo, provision_local_owner


@pytest.fixture
def settings(monkeypatch):
    for name in ("APP_ENV", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(name, raising=False)
    values = SimpleNamespace(
        database_url="postgresql+psycopg://fixture@127.0.0.1:5432/marketpilot_creative_demo",
        app_env="development", pilot_process=None, auth_trusted_origin=demo.DEMO_ORIGIN,
        auth_registration_enabled=False, auth_smtp=None, auth_mail_transport=None,
        auth_mail_smtp_file=None, creative_demo_enabled=True,
    )
    monkeypatch.setattr(config, "settings", values)
    return values


@pytest.fixture
def command(settings, monkeypatch):
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.scalar.side_effect = [demo.DEMO_DATABASE, None, demo.DEMO_DATABASE, None]
    connection.scalars.return_value.all.return_value = [PILOT_SCHEMA_REVISION]
    factory = Mock(return_value=engine)
    monkeypatch.setattr(demo, "create_engine", factory)
    session_factory = MagicMock()
    db = session_factory.return_value.__enter__.return_value
    db.connection.return_value = connection
    db.scalar.return_value = None
    monkeypatch.setattr(demo, "Session", session_factory)
    password = token_urlsafe(24)
    prompt = Mock(return_value=" Demo.Owner@example.test ")
    hidden = Mock(return_value=password)
    monkeypatch.setattr("builtins.input", prompt)
    monkeypatch.setattr(demo, "getpass", hidden)
    return SimpleNamespace(engine=engine, connection=connection, factory=factory, db=db,
                           prompt=prompt, hidden=hidden, password=password)


@pytest.mark.parametrize("field,value", [
    ("database_url", "postgresql+psycopg://fixture@127.0.0.1:5432/govreach"),
    ("database_url", "postgresql+psycopg://fixture@127.0.0.1:5432/marketpilot_integration_test"),
    ("database_url", "postgresql+psycopg://fixture@127.0.0.1:5433/marketpilot_creative_demo"),
    ("database_url", "postgresql+psycopg://fixture@127.0.0.1/marketpilot_creative_demo"),
    ("database_url", "postgresql+psycopg://fixture@192.0.2.1:5432/marketpilot_creative_demo"),
    ("database_url", "postgresql+psycopg://fixture@localhost:5432/marketpilot_creative_demo"),
    ("database_url", "postgresql+psycopg://fixture@127.0.0.1:5432/marketpilot_creative_demo?host=other.test"),
    ("database_url", "postgresql+psycopg://fixture@127.0.0.1:word/marketpilot_creative_demo"),
    ("database_url", "postgresql://fixture@127.0.0.1:5432/marketpilot_creative_demo"),
    ("database_url", "postgresql+psycopg://127.0.0.1:5432/marketpilot_creative_demo"),
    ("database_url", "sqlite://"),
    ("auth_trusted_origin", "http://127.0.0.1:8443"),
    ("auth_trusted_origin", "https://localhost:8443"),
    ("auth_trusted_origin", "https://127.0.0.1:8443/"),
    ("auth_smtp", object()),
    ("auth_mail_transport", "smtp"),
    ("auth_mail_smtp_file", "fixture.json"),
    ("auth_registration_enabled", True),
    ("creative_demo_enabled", False),
    ("app_env", "pilot"),
    ("pilot_process", "api"),
])
def test_refuses_unsafe_configuration_before_prompt_or_connection(settings, command, field, value):
    setattr(settings, field, value)
    assert demo.main() == 1
    command.factory.assert_not_called()
    command.prompt.assert_not_called()


@pytest.mark.parametrize("name,value", [("APP_ENV", "pilot"), ("PGSERVICE", "fixture"), ("PGSERVICEFILE", "fixture")])
def test_refuses_pilot_process_and_libpq_service_configuration(command, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert demo.main() == 1
    command.factory.assert_not_called()
    command.prompt.assert_not_called()


@pytest.mark.parametrize("identity,hold,revisions", [
    ("govreach", None, [PILOT_SCHEMA_REVISION]),
    (demo.DEMO_DATABASE, HOLD_PREFIX + "fixture", [PILOT_SCHEMA_REVISION]),
    (demo.DEMO_DATABASE, None, ["b7e4c92af016"]),
])
def test_checks_live_database_and_schema_before_prompt(command, identity, hold, revisions):
    command.connection.scalar.side_effect = [identity, hold]
    command.connection.scalars.return_value.all.return_value = revisions
    assert demo.main() == 1
    assert "current_database()" in str(command.connection.scalar.call_args_list[0].args[0])
    command.prompt.assert_not_called()
    command.db.add.assert_not_called()
    command.engine.dispose.assert_called_once()


def test_refuses_missing_schema_without_leaking_exception_details(command, capsys):
    command.connection.scalars.side_effect = SQLAlchemyError("private diagnostic")
    assert demo.main() == 1
    command.prompt.assert_not_called()
    command.db.add.assert_not_called()
    assert "private diagnostic" not in capsys.readouterr().out


def test_provisions_a_verified_argon2id_account(command, monkeypatch, capsys):
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.1")
    assert demo.main() == 0
    assert command.factory.call_args.kwargs["connect_args"]["hostaddr"] == "127.0.0.1"
    assert command.factory.call_args.kwargs["hide_parameters"] is True
    command.db.add.assert_called_once()
    user = command.db.add.call_args.args[0]
    assert user.email == "Demo.Owner@example.test" and user.email_normalized == "demo.owner@example.test"
    assert user.email_verified_at is not None and user.disabled_at is None
    assert user.password_hash.startswith("$argon2id$")
    assert verify_password(command.password, user.password_hash)
    assert command.connection.scalar.call_count == 4
    output = capsys.readouterr()
    assert command.password not in output.out + output.err
    assert user.password_hash not in output.out + output.err


def test_rechecks_database_after_prompt_before_writing(command):
    command.connection.scalar.side_effect = [demo.DEMO_DATABASE, None, "govreach"]
    assert demo.main() == 1
    command.prompt.assert_called_once()
    command.db.add.assert_not_called()


def test_refuses_existing_normalized_email(command, capsys):
    command.db.scalar.return_value = object()
    assert demo.main() == 1
    command.db.add.assert_not_called()
    assert "already exists" in capsys.readouterr().out


def test_concurrent_duplicate_refusal_is_redacted(command, capsys):
    original = Exception("private conflict")
    original.diag = SimpleNamespace(constraint_name="uq_users_email_normalized")
    command.db.begin.return_value.__exit__.side_effect = IntegrityError("private SQL", {}, original)
    assert demo.main() == 1
    output = capsys.readouterr().out
    assert "already exists" in output and "private" not in output


@pytest.mark.parametrize("password", ["short", "password12345678"])
def test_rejects_weak_passphrase_without_writing(command, password, capsys):
    command.hidden.return_value = password
    assert demo.main() == 1
    command.db.add.assert_not_called()
    assert password not in capsys.readouterr().out


def test_refuses_terminal_without_hidden_input(command):
    def unavailable(*args):
        warnings.warn("No hidden input", GetPassWarning)
        pytest.fail("Echoed input fallback was allowed")

    command.hidden.side_effect = unavailable
    assert demo.main() == 1
    command.db.add.assert_not_called()


def test_original_provisioner_still_refuses_demo_database(settings, monkeypatch):
    monkeypatch.setattr(provision_local_owner, "settings", settings)
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("Original provisioner accepted demo database")))
    assert provision_local_owner.main() == 1
