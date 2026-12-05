import base64
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app import main, pilot
from app.api.dependencies.auth import SESSION_COOKIE_NAME
from app.core.config import AuthRateLimit, PILOT_SCHEMA_REVISION, Settings, load_settings, settings
from app.core.database import get_db, verify_pilot_database
from app.models import AuthRateLimitBucket
from scripts.diagnostic_auth import seed_user


HOST = "pilot.example.test"
ORIGIN = f"https://{HOST}"
PROXY = "172.30.240.2"
FORWARDED = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.168.40.10"}


@pytest.fixture
def pilot_options(tmp_path, monkeypatch):
    password_file = tmp_path / "test-password"
    password_file.write_text("Synthetic_" + "a1b2c3d4e5f6" * 3, encoding="ascii")
    keyring = tmp_path / "test-keyring.json"
    keyring.write_text(json.dumps({"active": "test", "keys": {
        "test": base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("="),
    }}), encoding="ascii")
    # Host unit tests supply fixture bytes. Mount permissions are tested separately.
    monkeypatch.setattr("app.core.mail_crypto._read_pilot_keyring", lambda path: path.read_text(encoding="ascii"))
    return dict(
        app_env="pilot", app_debug=False, database_url="", pilot_process="api",
        pilot_canonical_host=HOST, auth_trusted_origin=ORIGIN, pilot_trusted_proxy_ip=PROXY,
        pilot_database_password_file=password_file, auth_mail_keyring_file=keyring,
    )


def test_pilot_uses_dedicated_database_roles_and_redacts_dsn(pilot_options):
    runtime = Settings(_env_file=None, **pilot_options)
    migrator = Settings(_env_file=None, **{**pilot_options, "pilot_process": "migrate"})
    assert make_url(runtime.database_url).username == "marketpilot_runtime"
    assert make_url(migrator.database_url).username == "marketpilot_migrator"
    assert make_url(runtime.database_url).database == "marketpilot_pilot"
    assert make_url(runtime.database_url).host == "db"
    assert "database_url" not in runtime.model_dump()
    assert "Synthetic_" not in repr(runtime)


@pytest.mark.parametrize("overrides", [
    {"auth_trusted_origin": "http://pilot.example.test"},
    {"auth_trusted_origin": "https://*.example.test"},
    {"auth_trusted_origin": "https://other.example.test"},
    {"pilot_canonical_host": None},
    {"pilot_canonical_host": "a.localhost", "auth_trusted_origin": "https://a.localhost"},
    {"pilot_canonical_host": "localhost.localdomain", "auth_trusted_origin": "https://localhost.localdomain"},
    {"pilot_canonical_host": "127.0.0.1", "auth_trusted_origin": "https://127.0.0.1"},
    {"pilot_trusted_proxy_ip": None}, {"pilot_trusted_proxy_ip": "*"},
    {"pilot_trusted_proxy_ip": "10.0.0.0/8"}, {"pilot_trusted_proxy_ip": "127.0.0.1"},
    {"pilot_trusted_proxy_ip": "203.0.113.1"}, {"app_debug": True},
    {"pilot_process": None}, {"pilot_database_password_file": None},
    {"auth_mail_keyring_file": None}, {"auth_mail_transport": "smtp"},
    {"pilot_process": "mail"}, {"pilot_process": "mail", "auth_mail_transport": "smtp"},
    {"database_url": "postgresql+psycopg://govreach@127.0.0.1/govreach"},
    {"database_url": "sqlite://"},
    {"auth_registration_enabled": True}, {"auth_pilot_emails": ["owner@example.test"]},
    {"auth_smtp": {"host": "mail.example.test", "sender": "a@example.test", "username": "a", "password": "synthetic"}},
    {"gemini_api_key": "synthetic"}, {"gemini_cost_bound": {
        "model": "gemini-example", "max_billable_input_tokens": 1, "max_billable_output_tokens": 1,
        "input_microusd_per_million_tokens": 1, "output_microusd_per_million_tokens": 1, "fixed_microusd_per_call": 0,
    }},
    {"app_env": "production"},
])
def test_pilot_rejects_unsafe_settings(pilot_options, overrides):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**pilot_options, **overrides})


@pytest.mark.parametrize("value", ["", "govreach_password", "replace-" + "x" * 35, "line\nbreak" * 7])
def test_pilot_rejects_unsafe_password_files(pilot_options, value):
    pilot_options["pilot_database_password_file"].write_text(value, encoding="ascii")
    with pytest.raises(ValidationError, match="password file requires"):
        Settings(_env_file=None, **pilot_options)


def test_pilot_entry_point_rejects_implicit_development(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(SystemExit, match="requires APP_ENV=pilot"):
        pilot.main()


def test_pilot_entry_point_runs_one_worker_without_automatic_proxy_trust(monkeypatch):
    monkeypatch.setenv("APP_ENV", "pilot")
    monkeypatch.setattr(settings, "app_env", "pilot")
    monkeypatch.setattr(settings, "pilot_process", "api")
    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)
    pilot.main()
    assert run.call_args.kwargs == {"host": "0.0.0.0", "port": 8000, "workers": 1,
                                    "proxy_headers": False, "access_log": False}


def test_pilot_process_ignores_developer_dotenv(pilot_options, tmp_path, monkeypatch):
    monkeypatch.setattr(Settings, "model_config", {
        **Settings.model_config, "env_file": tmp_path / ".env",
    })
    (tmp_path / ".env").write_text("DATABASE_URL=sqlite://\nAUTH_REGISTRATION_ENABLED=true\n", encoding="ascii")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for name, value in pilot_options.items():
        if name != "database_url":
            monkeypatch.setenv(name.upper(), str(value))
    assert not load_settings().auth_registration_enabled
    monkeypatch.delenv("PILOT_DATABASE_PASSWORD_FILE")
    with pytest.raises(ValidationError, match="dedicated process role and PostgreSQL password file"):
        load_settings()


@pytest.mark.parametrize("identity", [
    ("govreach", "marketpilot_runtime", False, False),
    ("marketpilot_pilot", "marketpilot_migrator", False, True),
    ("marketpilot_pilot", "marketpilot_runtime", True, False),
    ("marketpilot_pilot", "marketpilot_runtime", False, True),
])
def test_pilot_rejects_wrong_database_or_elevated_runtime(identity):
    connection = Mock()
    connection.execute.return_value.one.return_value = identity
    with pytest.raises(RuntimeError, match="database identity|PostgreSQL identity"):
        verify_pilot_database(connection, process="api", require_head=True)
    connection.execute.assert_called_once()


def test_pilot_rejects_stale_revision():
    connection = Mock()
    connection.execute.return_value.one.return_value = ("marketpilot_pilot", "marketpilot_runtime", False, False)
    connection.execute.return_value.scalars.return_value.all.return_value = ["d7b43a09f3ce"]
    with pytest.raises(RuntimeError, match="revision does not match"):
        verify_pilot_database(connection, process="api", require_head=True)


def test_pilot_rejects_unexpected_runtime_write_privileges():
    connection = Mock()
    connection.execute.return_value.one.return_value = ("marketpilot_pilot", "marketpilot_runtime", False, False)
    connection.execute.return_value.scalars.return_value.all.return_value = [PILOT_SCHEMA_REVISION]
    connection.scalar.return_value = True
    with pytest.raises(RuntimeError, match="runtime has unsafe privileges"):
        verify_pilot_database(connection, process="api", require_head=True)


@pytest.fixture
def pilot_application(pilot_options, test_engine, monkeypatch):
    validated = Settings(_env_file=None, **pilot_options)
    for name in ("app_env", "pilot_process", "pilot_canonical_host", "pilot_trusted_proxy_ip", "auth_trusted_origin"):
        monkeypatch.setattr(settings, name, getattr(validated, name))
    application = main.create_app()

    def db():
        with Session(test_engine) as session:
            yield session

    application.dependency_overrides[get_db] = db
    return application


@pytest.mark.parametrize(("peer", "scheme", "headers"), [
    ("172.30.240.3", "http", FORWARDED),
    (PROXY, "https", FORWARDED),
    (PROXY, "http", {"X-Forwarded-For": "192.168.40.10"}),
    (PROXY, "http", {**FORWARDED, "Host": "wrong.example.test"}),
    (PROXY, "http", {**FORWARDED, "Host": HOST + ":443"}),
    (PROXY, "http", {**FORWARDED, "X-Forwarded-For": "192.168.40.10, 192.168.40.11"}),
    (PROXY, "http", [*FORWARDED.items(), ("X-Forwarded-For", "192.168.40.11")]),
])
def test_pilot_ingress_rejects_untrusted_transport_and_headers(pilot_application, peer, scheme, headers):
    client = TestClient(pilot_application, base_url=f"{scheme}://{HOST}", client=(peer, 45000))
    response = client.get("/health", headers=headers)
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"


def test_pilot_trusted_proxy_preserves_auth_tenant_scope_and_ip_limit(pilot_application, test_engine, monkeypatch):
    email = "synthetic-owner@example.test"
    with Session(test_engine) as db, db.begin():
        _, password = seed_user(db, email)
    monkeypatch.setattr(settings, "auth_login_limit", AuthRateLimit(per_ip=1, per_account=8))
    client = TestClient(pilot_application, base_url=f"http://{HOST}", client=(PROXY, 45000), headers=FORWARDED)
    assert client.get("/health").status_code == 200
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/api/v1/businesses").status_code == 401
    assert "access-control-allow-origin" not in client.get("/health", headers={"Origin": "http://localhost:5173"}).headers
    body = {"email": email, "password": password}
    login_url = "/api/v1/auth/login"
    assert client.post(login_url, json=body, headers={"Origin": "https://wrong.example.test",
                                                     "X-MarketPilot-Login": "1"}).status_code == 403
    proof = {"Origin": ORIGIN, "X-MarketPilot-Login": "1", "X-Real-IP": "192.168.40.111"}
    login = client.post(login_url, json=body, headers=proof)
    assert login.status_code == 200
    cookie = login.headers["set-cookie"].lower()
    assert cookie.startswith(SESSION_COOKIE_NAME.lower() + "=")
    assert all(flag in cookie for flag in ("secure", "httponly", "samesite=lax", "path=/"))
    assert "domain=" not in cookie
    assert login.headers["cache-control"] == "no-store"
    assert client.post(login_url, json=body, headers={**proof, "X-Real-IP": "192.168.40.112"}).status_code == 429
    with Session(test_engine) as db:
        ip_digest = sha256(b"login:ip:192.168.40.10").digest()
        assert db.scalar(select(AuthRateLimitBucket.attempts).where(AuthRateLimitBucket.key_digest == ip_digest)) == 2

    # TestClient connects on the inner HTTP hop. The real edge test exercises browser cookie forwarding.
    client.headers.update({"Cookie": f"{SESSION_COOKIE_NAME}={login.cookies[SESSION_COOKIE_NAME]}", "Origin": ORIGIN})
    business_path = "/api/v1/businesses"
    assert client.post(business_path, json={"display_name": "Synthetic Shop"}).status_code == 403
    client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
    created = client.post(business_path, json={"display_name": "Synthetic Shop"})
    assert created.status_code == 201
    assert client.get("/api/v1/campaigns", headers={"X-Business-ID": "00000000-0000-0000-0000-000000000001"}).status_code == 404
    client.headers["X-Business-ID"] = created.json()["id"]
    campaign = client.post("/api/v1/campaigns", json={"title": "Synthetic campaign", "objective": "Seat belt use"})
    assert campaign.status_code == 201
    disabled = client.post(f"/api/v1/campaigns/{campaign.json()['id']}/generate-text", json={"audience": "Drivers"})
    assert disabled.status_code == 503
    assert client.get(f"/api/v1/campaigns/{campaign.json()['id']}/contents").json() == []
