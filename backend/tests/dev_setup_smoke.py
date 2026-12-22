"""Opt-in smoke test of the real loopback Vite HTTPS proxy and fake-provider API."""

import os
import socket
import ssl
import subprocess
from secrets import token_hex
from time import monotonic, sleep

import httpx
import pytest
from alembic import command
from alembic.runtime.migration import MigrationContext
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app.core.config import settings
from app.core.database import get_db
from app.core.recovery_guard import PILOT_SCHEMA_REVISION
from app.main import app
from app.api.dependencies.text import get_text_provider
from app.api.v1.auth import get_mail_keys
from browser_e2e import FRONTEND, make_test_certificate, serve_loopback
from postgres_integration import require_test_connection
from scripts.diagnostic_auth import seed_user


ORIGIN = "https://127.0.0.1:8443"


def test_vite_proxy_smoke(request, provider, monkeypatch, tmp_path):
    if not request.config.getoption("--postgres-integration"):
        pytest.fail("Use --postgres-integration with the dedicated test database for the proxy smoke test.")
    vite = FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite.is_file():
        pytest.fail("Run npm ci in frontend first.")
    for port in (8443, 8444):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                pytest.fail(f"Loopback port {port} is in use. Stop your local dev stack before this test.", pytrace=False)

    config, engine = request.getfixturevalue("postgres_migration_db")
    command.upgrade(config, "head")
    schema = engine.dialect.default_schema_name
    assert schema.startswith("marketpilot_it_")
    email = "proxy-smoke@example.test"
    with Session(engine) as db, db.begin():
        require_test_connection(db.connection(), schema)
        assert MigrationContext.configure(db.connection()).get_current_revision() == PILOT_SCHEMA_REVISION
        _, password = seed_user(db, email)

    def isolated_db():
        with Session(engine) as db:
            require_test_connection(db.connection(), schema)
            yield db

    def no_mail():
        pytest.fail("The closed proxy smoke test must never need a mail transport.")

    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
    monkeypatch.setitem(app.dependency_overrides, get_mail_keys, no_mail)
    monkeypatch.setattr(settings, "auth_registration_enabled", False)
    marker = token_hex(16)

    async def smoke_app(scope, receive, send):
        if (app.dependency_overrides.get(get_text_provider, lambda: None)() is not provider
                or provider.provider_name != "fake" or app.dependency_overrides.get(get_db) is not isolated_db
                or app.dependency_overrides.get(get_mail_keys) is not no_mail):
            await JSONResponse({"detail": "Smoke isolation unavailable"}, status_code=503)(scope, receive, send)
        elif scope["path"] == "/health":
            await JSONResponse({"status": "healthy"}, headers={"X-MarketPilot-Smoke": marker})(scope, receive, send)
        else:
            await app(scope, receive, send)

    cert, key = make_test_certificate(tmp_path)
    trust = ssl.create_default_context(cafile=str(cert))
    env = {
        **os.environ, "MARKETPILOT_DEV_TLS_CERT": str(cert), "MARKETPILOT_DEV_TLS_KEY": str(key),
        "NODE_EXTRA_CA_CERTS": str(cert),
    }
    env.pop("MARKETPILOT_TEST_DATABASE_URL", None)
    with serve_loopback(smoke_app, cert, key, monkeypatch, port=8444, trusted_origin=ORIGIN):
        with (tmp_path / "vite.log").open("wb") as log:
            node = subprocess.Popen(["node", str(vite)], cwd=FRONTEND, env=env,
                                    stdout=log, stderr=subprocess.STDOUT,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                with httpx.Client(base_url=ORIGIN, verify=trust, trust_env=False, timeout=3) as client:
                    check_proxy(client, node, marker, email, password)
            finally:
                if node.poll() is None:
                    node.terminate()
                    try:
                        node.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        node.kill()
                        node.wait(timeout=5)


def check_proxy(client, node, marker, email, password):
    deadline = monotonic() + 20
    while monotonic() < deadline and node.poll() is None:
        try:
            response = client.get("/health")
        except httpx.TransportError:
            sleep(0.2)
            continue
        if response.status_code == 200:
            assert response.headers.get("X-MarketPilot-Smoke") == marker
            break
        sleep(0.2)
    else:
        pytest.fail("The disposable Vite HTTPS proxy did not reach its isolated API. See the temporary Vite log.")

    assert "/@vite/client" in client.get("/").text
    assert client.get("/api/v1/auth/capabilities").json() == {"registration_enabled": False}
    assert client.get("/api/v1/businesses").status_code == 401
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password},
                        headers={"Origin": ORIGIN, "X-MarketPilot-Login": "1"})
    assert login.status_code == 200
    cookie = login.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("secure", "httponly", "samesite=lax"))
    headers = {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}
    business = client.post("/api/v1/businesses", headers=headers, json={"display_name": "Isolated proxy business"})
    assert business.status_code == 201
    headers["X-Business-ID"] = business.json()["id"]
    campaign = client.post("/api/v1/campaigns", headers=headers, json={
        "title": "Synthetic proxy campaign", "objective": "Promote seat belt use", "language": "both",
    })
    assert campaign.status_code == 201
    draft = client.post(f"/api/v1/campaigns/{campaign.json()['id']}/generate-text", headers=headers,
                        json={"audience": "Drivers"})
    assert draft.status_code == 201
    assert {(item["language"], item["provider"]) for item in draft.json()["contents"]} == {
        ("arabic", "fake"), ("english", "fake"),
    }
