"""Opt-in browser tests against a loopback copy of the real app."""

import json
import os
import re
import shutil
import socket
import subprocess
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import compare_digest, token_hex
from threading import Thread
from uuid import UUID

import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.staticfiles import StaticFiles

from app.api.dependencies.auth import SESSION_COOKIE_NAME
from app.api.v1.auth import get_mail_keys
from app.core.database import get_db
from app.core.config import settings
from app.core.mail_crypto import MailKeys
from app.core.security import hash_password
from app.creative_local_image import LocalImageFailed, profile_digest
from app.creative_storage import LocalAssetStore
from app.main import app
from app.models import AuthSession, Business, Campaign, Membership, User
from app.models.creative import reservations
from app.api.dependencies.text import get_text_provider
from app.providers.text import GenerationError
from app.services.auth import resolve_session
from app.services import creative
from app.services.creative import process_one as process_creative
from app.services.mail_outbox import process_one
from postgres_integration import TEST_DATABASE, TEST_URL_ENV, require_test_connection


FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
PILOT_HEADERS = FRONTEND.parent / "deploy" / "pilot" / "security-headers.conf"


class FrontendFiles(StaticFiles):
    # Exercise the ingress script/style policy in Chromium over the existing isolated HTTPS harness.
    csp = re.search(r'^add_header Content-Security-Policy "([^"]+)" always;$',
                    PILOT_HEADERS.read_text(encoding="utf-8"), re.MULTILINE).group(1)

    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or Path(path).suffix:
                raise
            response = await super().get_response("index.html", scope)
        response.headers["Content-Security-Policy"] = self.csp
        return response


@contextmanager
def serve_loopback(test_app, cert, key, monkeypatch, *, port=0, trusted_origin=None):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
        listener.listen()
        url = f"https://127.0.0.1:{listener.getsockname()[1]}"
        monkeypatch.setattr(settings, "auth_trusted_origin", trusted_origin or url)
        server = uvicorn.Server(uvicorn.Config(
            test_app, lifespan="off", access_log=False, log_level="warning",
            timeout_graceful_shutdown=5, proxy_headers=False,
            ssl_certfile=str(cert), ssl_keyfile=str(key),
        ))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            yield url
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            if thread.is_alive():
                raise RuntimeError("The browser test server did not shut down cleanly.")


def seed_browser_accounts(engine):
    password_hash = hash_password("synthetic browser test passphrase")
    with Session(engine) as db, db.begin():
        shared = Business(display_name="Shared Bakery")
        alternate = Business(display_name="Alternate Studio")
        isolated = Business(display_name="Private Workshop")
        for name, memberships in (
            ("owner", [(shared, "owner"), (alternate, "owner")]),
            ("creative-owner", [(shared, "owner")]),
            ("editor", [(shared, "editor")]),
            ("viewer", [(shared, "viewer")]),
            ("other", [(isolated, "owner")]),
            ("tab-owner", [(shared, "owner"), (alternate, "owner")]),
            ("tab-replacement", [(isolated, "owner")]),
            ("revoked-owner", [(shared, "owner"), (alternate, "owner")]),
            ("expiry-owner", [(shared, "owner"), (alternate, "owner")]),
            ("verify", []), ("recover", []), ("limits", []),
        ):
            email = f"{name}@browser.example.test"
            user = User(email=email, email_normalized=email, password_hash=password_hash,
                        email_verified_at=None if name == "verify" else datetime.now(timezone.utc))
            db.add(user)
            for business, role in memberships:
                db.add(Membership(business=business, user=user, role=role))
        db.add(Campaign(title="Quarantined browser fixture", objective="Unassigned historical campaign",
                        domain="traffic_safety", language="both", status="draft"))


def make_test_certificate(tmp_path):
    openssl = shutil.which(os.environ.get("MARKETPILOT_TEST_OPENSSL", "openssl"))
    if not openssl:
        pytest.fail("Set MARKETPILOT_TEST_OPENSSL to the OpenSSL executable for ephemeral browser test TLS.")
    cert, key = tmp_path / "https.pem", tmp_path / "https.key"
    subprocess.run([
        openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
        "-out", str(cert), "-keyout", str(key),
    ], check=True, capture_output=True, timeout=20)
    return cert, key


@pytest.fixture
def browser_database(request, monkeypatch, tmp_path):
    if "MARKETPILOT_STAGE4B_FAKE_IMAGE" in os.environ:
        if (os.environ.get(TEST_URL_ENV) or request.config.getoption("--postgres-integration")
                or any(key.startswith("MARKETPILOT_STAGE3E_") for key in os.environ)):
            pytest.fail("Container walkthrough requires a fresh environment without database or GPU settings")
        monkeypatch.syspath_prepend(str(FRONTEND.parent))
        from browser_container import TemporaryCluster

        directory = tmp_path / "docker"
        directory.mkdir()
        cluster = TemporaryCluster(directory, os.environ["MARKETPILOT_STAGE4B_FAKE_IMAGE"])
        with cluster.database(monkeypatch) as engine:
            yield Config(str(FRONTEND.parent / "backend" / "alembic.ini")), engine, cluster
        return
    if not request.config.getoption("--postgres-integration"):
        pytest.fail("Use --postgres-integration with the dedicated test database for browser tests.")
    config, engine = request.getfixturevalue("postgres_migration_db")
    yield config, engine, None


def test_browser_workflows(browser_database, provider, monkeypatch, tmp_path):
    browser_cli = FRONTEND / "node_modules" / "@playwright" / "test" / "cli.js"
    if not browser_cli.is_file():
        pytest.fail("Run npm ci in frontend to install the browser test runner.")
    cert, key = make_test_certificate(tmp_path)
    config, engine, cluster = browser_database
    with engine.connect() as connection:
        schema = connection.dialect.default_schema_name
        if connection.dialect.name != "postgresql" or not re.fullmatch(
            r"marketpilot_it_[0-9a-f]{32}", schema or "",
        ):
            pytest.fail("Browser tests require a dedicated PostgreSQL test schema.")
        require_test_connection(connection, schema)

    def test_db():
        with Session(engine) as session:
            require_test_connection(session.connection(), schema)
            yield session

    fake_dependency = app.dependency_overrides.get(get_text_provider)
    if fake_dependency is None or fake_dependency() is not provider or provider.provider_name != "fake":
        pytest.fail("Browser tests require the server-side fake text provider.")
    monkeypatch.setitem(app.dependency_overrides, get_db, test_db)
    messages = []

    class FakeMailer:
        def send(self, address, purpose, token):
            messages.append({"email": address, "purpose": purpose, "token": token})
            return "accepted"

    mailbox = FakeMailer()
    keys = MailKeys("test-v1", {"test-v1": bytes(range(32))})

    def fake_mail_keys():
        return keys

    monkeypatch.setitem(app.dependency_overrides, get_mail_keys, fake_mail_keys)
    monkeypatch.setattr(settings, "auth_registration_enabled", False)
    monkeypatch.setattr(settings, "auth_pilot_emails", [])
    monkeypatch.setattr(settings, "auth_smtp", None)
    creative_root = tmp_path / "creative-media"
    creative_root.mkdir(mode=0o700)
    monkeypatch.setattr(settings, "creative_storage_root", creative_root)
    monkeypatch.setattr(settings, "creative_demo_enabled", True)
    monkeypatch.setattr(settings, "creative_video_enabled", os.environ.get("MARKETPILOT_TEST_VIDEO") == "1")
    creative_store = LocalAssetStore(creative_root)
    # All browser contexts share the same loopback IP in this suite. The login
    # rate-limit scenario still exercises the production per-account threshold.
    monkeypatch.setattr(settings, "auth_login_limit", settings.auth_login_limit.model_copy(update={"per_ip": 100}))
    original_generate = provider.generate

    def generate(instructions, input_data, languages):
        packages = original_generate(instructions, input_data, languages)
        audience = json.loads(input_data)["audience"]
        if audience == "E2E provider failure":
            raise GenerationError(503, "E2E_INTERNAL_PROVIDER_DETAIL")
        if audience == "E2E unsupported claim":
            packages["english"] = packages["english"].model_copy(update={"headline": "Save 75% today"})
        return packages

    monkeypatch.setattr(provider, "generate", generate)
    if cluster:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    else:
        command.upgrade(config, "head")
    seed_browser_accounts(engine)
    with engine.connect() as connection:
        revision = MigrationContext.configure(connection).get_current_revision()
        assert revision == ScriptDirectory.from_config(config).get_current_head()
        business_id = connection.scalar(select(Business.id).where(Business.display_name == "Shared Bakery"))
    if cluster:
        from browser_container import browser_worker

        worker = browser_worker(cluster, engine, creative_store, business_id, monkeypatch)
    else:
        worker = nullcontext()
        digest = profile_digest()
        monkeypatch.setattr(settings, "creative_image_backend", "local_fake")
        monkeypatch.setattr(settings, "creative_local_image_business_id", business_id)
        monkeypatch.setattr(creative, "verified_profile", lambda _: digest)
        monkeypatch.setattr(creative, "verify_demo_database", lambda connection: require_test_connection(connection, schema))

    dist = tmp_path / "dist"
    env = {key: value for key, value in os.environ.items()
           if key not in (TEST_URL_ENV, "DATABASE_URL") and not key.startswith(("MARKETPILOT_STAGE", "MARKETPILOT_LINUX_"))}
    env["MARKETPILOT_E2E_CONTAINER"] = "1" if cluster else "0"
    subprocess.run(
        ["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(dist), "--no-emptyOutDir"],
        cwd=FRONTEND, env=env, check=True, timeout=60,
    )
    frontend = FrontendFiles(directory=dist, html=True)
    token = token_hex(16)

    async def test_app(scope, receive, send):
        path = scope.get("path", "")
        if path.startswith(("/__e2e/", "/api/v1/")):
            if (
                app.dependency_overrides.get(get_text_provider) is not fake_dependency
                or app.dependency_overrides.get(get_db) is not test_db
                or app.dependency_overrides.get(get_mail_keys) is not fake_mail_keys
            ):
                await JSONResponse({"detail": "Browser test isolation is unavailable"}, status_code=503)(
                    scope, receive, send,
                )
                return
            if path.startswith("/__e2e/"):
                req = Request(scope, receive)
                payload = None
                if (not cluster or path == "/__e2e/status") and compare_digest(req.headers.get("x-marketpilot-e2e", ""), token):
                    if path == "/__e2e/status":
                        payload = {
                            "database": TEST_DATABASE, "schema": schema, "revision": revision,
                            "provider": "fake", "provider_calls": len(provider.calls), "mail": "fake",
                        }
                    if path == "/__e2e/mail":
                        while process_one(engine, keys, mailbox):
                            pass
                        payload = [item for item in messages if item["email"] == req.query_params.get("email")]
                    if path == "/__e2e/creative/step" and req.method == "POST":
                        with engine.connect() as checked:
                            require_test_connection(checked, schema)
                        with monkeypatch.context() as step:
                            if req.query_params.get("simulate") == "image-failure":
                                def fail_background(*_):
                                    raise LocalImageFailed()

                                step.setattr(creative, "render_fake", fail_background)
                            payload = {"processed": process_creative(engine, creative_store)}
                    if path == "/__e2e/creative/local-image":
                        with engine.connect() as checked:
                            require_test_connection(checked, schema)
                            reservation = checked.execute(select(reservations).where(
                                reservations.c.job_id == UUID(req.query_params["job"]),
                            )).mappings().one()
                        payload = {"profiled": reservation["local_image_profile_digest"] == digest,
                                   "released": reservation["released_at"] is not None}
                    if path == "/__e2e/revoke-membership" and req.method == "POST":
                        business_id = UUID((await req.json())["business_id"])
                        with Session(engine) as db, db.begin():
                            require_test_connection(db.connection(), schema)
                            session = resolve_session(db, req.cookies.get(SESSION_COOKIE_NAME))
                            assert session.user.email == "revoked-owner@browser.example.test"
                            removed = db.execute(delete(Membership).where(
                                Membership.user_id == session.user.id, Membership.business_id == business_id,
                            ))
                            assert removed.rowcount == 1
                        payload = {"revoked": True}
                    if path == "/__e2e/session-deadline" and req.method == "POST":
                        mode = (await req.json()).get("mode")
                        if mode in {"idle", "absolute"}:
                            deadline = datetime.now(timezone.utc) + timedelta(seconds=5)
                            field = "idle_expires_at" if mode == "idle" else "absolute_expires_at"
                            with Session(engine) as db, db.begin():
                                require_test_connection(db.connection(), schema)
                                session = resolve_session(db, req.cookies.get(SESSION_COOKIE_NAME))
                                assert session.user.email == "expiry-owner@browser.example.test"
                                changed = db.execute(update(AuthSession).where(AuthSession.id == session.session_id)
                                                     .values({field: deadline}))
                                assert changed.rowcount == 1
                            payload = {"expires_at": deadline.isoformat()}
                response = JSONResponse(payload if payload is not None else {"detail": "Not found"},
                                        status_code=200 if payload is not None else 404,
                                        headers={"Cache-Control": "no-store"})
                await response(scope, receive, send)
                return
            await app(scope, receive, send)
        elif path == "/health":
            await app(scope, receive, send)
        else:
            await frontend(scope, receive, send)

    with worker, serve_loopback(test_app, cert, key, monkeypatch) as url:
        subprocess.run(
            ["node", str(browser_cli), "test", "--config", "e2e/playwright.config.mjs",
             "--output", str(tmp_path / "playwright")],
            cwd=FRONTEND,
            env={**env, "MARKETPILOT_E2E_URL": url, "MARKETPILOT_E2E_TOKEN": token},
            check=True, timeout=240,
        )
