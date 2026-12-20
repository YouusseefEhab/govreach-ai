"""Cryptographic fixtures and fake dispatch only. No operator keys, model or GPU."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from secrets import token_hex
from time import time
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_password
from app.creative_background import BackgroundFrame, RGB_BYTES
from app.main import app
from app.services import creative
from test_creative import enter_container, queue, store, test_engine
from test_creative_gpu import checked_review, gpu_module


@pytest.fixture
def signed(gpu_module, monkeypatch, tmp_path):
    from local_ai_linux import browser_approval as browser, stage3e_approval as base
    assert browser.REVIEWERS is not base.REVIEWERS and browser.OWNERS is not base.OWNERS
    monkeypatch.setattr(base, "ledger_path", lambda: tmp_path / "ledger" / "runs.sqlite3")
    device = uuid4()
    monkeypatch.setattr(base, "_host_binding", lambda: ("1" * 64, device))
    monkeypatch.setattr(base, "committed_revision", lambda: "2" * 40)
    ident = uuid4().hex
    root = tmp_path / ("marketpilot-stage3e-run-" + ident)
    root.mkdir()
    (root / "ui").mkdir()
    (root / "media").mkdir(mode=0o700)
    (root / "ui/index.html").write_bytes(b"reviewed test UI")
    (root / "https.pem").write_bytes(b"fixture certificate")
    candidate = base.REAL_CONTAINER_CANDIDATE
    data = dict(approval_id=ident, scope=browser.SCOPE, cases=[browser.CASE], root=str(root), root_id=base.isolation_id(root),
                ledger_id=base.initialize_ledger(), host_id=base.machine_id(), commit=base.committed_revision(),
                daemon_id="fixture", postgres_id="3"*64, system_id="4", endpoint="127.0.0.1:65000",
                image=candidate.image, profile_digest=candidate.digest, origin=browser.ORIGIN, wall_seconds=900,
                business_id=uuid4().hex, operator_id=uuid4().hex, campaign_id=77, max_attempts=1,
                plan_id=uuid4().hex, request_nonce=uuid4().hex,
                expires_at=(datetime.now(timezone.utc)+timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                **browser.bindings(root))
    keys = {}
    for role, attr, decision in (("independent_reviewer", "REVIEWERS", "approved"), ("project_owner", "OWNERS", "accepted")):
        keys[role] = key = Ed25519PrivateKey.generate()
        fp = sha256(key.public_key().public_bytes_raw()).hexdigest()
        monkeypatch.setattr(browser, attr, {fp: "fixture-" + role})
        data[role] = dict(identity="fixture-" + role, decision=decision)

    path = tmp_path / "envelope.json"

    def issue(domain=browser.DOMAIN, **changes):
        payload = {**data, **changes}
        message = domain + json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
        signatures = {k: dict(public_key=v.public_key().public_bytes_raw().hex(), signature=v.sign(message).hex())
                      for k, v in keys.items()}
        path.write_text(json.dumps(dict(payload=payload, signatures=signatures)), encoding="ascii")
        return path

    def launch(**changes):
        grant = browser.read_browser(issue(**changes))
        token = token_hex(32)
        base.consume(grant.approval, token, time()+600)
        monkeypatch.setenv("MARKETPILOT_STAGE3E_WATCHDOG_TOKEN", token)
        monkeypatch.setattr(base.os, "getppid", lambda: os.getpid())
        return grant

    return SimpleNamespace(issue=issue, launch=launch, browser=browser, base=base, root=root)


def test_signed_browser_domain_and_identity(signed, monkeypatch):
    b = signed.browser
    path = signed.issue()
    signed_payload = json.loads(path.read_bytes())
    payload = path.with_name("payload.json")
    payload.write_text(json.dumps(signed_payload["payload"]), encoding="ascii")
    assert b.signing_bytes(payload).startswith(b.DOMAIN)
    assert b.read_browser(path).campaign == 77
    with pytest.raises(ValueError):
        signed.base.read_approval(path)
    signed_payload["payload"]["operator_id"] = uuid4().hex
    path.write_text(json.dumps(signed_payload), encoding="ascii")
    with pytest.raises(ValueError, match="signature"):
        b.read_browser(path)
    with pytest.raises(ValueError, match="signature"):
        b.read_browser(signed.issue(domain=signed.base.DOMAIN))
    with pytest.raises(ValueError, match="Separate"):
        b.read_browser(signed.issue(project_owner={"identity": "fixture-independent_reviewer", "decision": "accepted"}))
    with monkeypatch.context() as child:
        child.setattr(b, "OWNERS", {})
        with pytest.raises(ValueError, match="Separate"):
            b.read_browser(signed.issue())
    (signed.root / "ui/index.html").write_bytes(b"edited")
    with pytest.raises(ValueError, match="assets"):
        b.read_browser(signed.issue())


@pytest.mark.parametrize("role", ["independent_reviewer", "project_owner"])
def test_signed_host_requires_both_signatures_and_matching_gpu(signed, role, monkeypatch):
    # Issue two otherwise identical test envelopes for different synthetic boards.
    machine = uuid4()
    def binding(device):
        row = f"0, GPU-{device}, NVIDIA GeForce RTX 3060 Laptop GPU, 6144, 610.60".encode()
        return signed.base._reviewed_host_binding(machine, row)

    original, replacement = binding(uuid4()), binding(uuid4())
    monkeypatch.setattr(signed.base, "_host_binding", lambda: original)
    path = signed.issue(host_id=original[0])
    first = json.loads(path.read_bytes())
    grant = signed.browser.read_browser(path)
    assert grant.approval.gpu_uuid == original[1]
    assert str(original[1]) not in repr(grant) + path.read_text()
    monkeypatch.setattr(signed.base, "_host_binding", lambda: replacement)
    with pytest.raises(ValueError, match="scope"):
        signed.browser.read_browser(path)
    path = signed.issue(host_id=replacement[0])
    second = json.loads(path.read_bytes())
    second["signatures"][role] = first["signatures"][role]
    path.write_text(json.dumps(second), encoding="ascii")
    with pytest.raises(ValueError, match="signature"):
        signed.browser.read_browser(path)


@pytest.mark.parametrize("change", [
    {"max_attempts": True}, {"max_attempts": 2}, {"scope": "stage3e-disposable-synthetic-only"},
    {"cases": ["one-reviewed-draft"]}, {"origin": "http://127.0.0.1:18443"}, {"campaign_id": 0},
    {"host_id": "0"*64}, {"commit": "0"*40}, {"profile_digest": "0"*64}, {"image": "other"},
    {"expires_at": "2000-01-01T00:00:00Z"}, {"media_id": "0"*64}, {"extra": 1},
])
def test_browser_rejects_signed_wrong_scope(signed, change):
    with pytest.raises(ValueError):
        signed.browser.read_browser(signed.issue(**change))


def test_browser_replay_and_concurrent_attempts(signed):
    grant = signed.launch()
    with pytest.raises(ValueError, match="consumed"):
        signed.base.consume(grant.approval, token_hex(32), time()+400)

    def dispatch(**changes):
        grant.claim_dispatch(**{**dict(business=grant.business, actor=grant.operator, campaign=grant.campaign,
                                       plan=grant.plan, job=uuid4(), fence=uuid4(), nonce=uuid4(), attempt=1), **changes})

    for change in (dict(business=uuid4()), dict(actor=uuid4()), dict(campaign=78), dict(plan=uuid4()), dict(attempt=2)):
        with pytest.raises(ValueError, match="Outside"):
            dispatch(**change)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [pool.submit(dispatch) for _ in range(4)]
    assert sum(r.exception() is None for r in results) == 1
    assert sum("already consumed" in str(r.exception()) for r in results) == 3
    grant.media.rename(grant.media.with_name("previous"))
    grant.media.mkdir()
    with pytest.raises(ValueError, match="media"):
        grant.check()


def test_launcher_burns_before_child_failure(signed, monkeypatch):
    from local_ai_linux import browser_run

    path = signed.issue()
    (signed.root / "https.key").write_bytes(b"synthetic placeholder")
    monkeypatch.setattr(browser_run, "target", lambda grant: grant.check())
    monkeypatch.setattr(browser_run.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(browser_run, "getpass", lambda _: token_hex(24))
    monkeypatch.setenv(browser_run.TEST_URL_ENV, "synthetic-unreachable")

    def failed_child(module, arguments, *, cwd, environment, deadline):
        with pytest.raises(ValueError, match="consumed"):
            signed.base.assert_unused(signed.browser.read_browser(path).approval)
        assert module == "pytest" and arguments[-1] == "tests/browser_gpu_case.py::test_single_browser_draft"
        assert "MARKETPILOT_STAGE3E_RUN" not in environment
        return 124

    monkeypatch.setattr(browser_run, "run_bounded", failed_child)
    assert browser_run.run(path, signed.root / "absent") == 124
    with pytest.raises(ValueError, match="consumed"):
        browser_run.verify(path)


@pytest.mark.parametrize("video_locale", [None, "en", "ar-EG"])
def test_browser_private_case_fake_only(signed, monkeypatch, test_engine, store, video_locale):
    import browser_gpu_case as case

    cases = [signed.browser.CASE] + ([signed.browser.VIDEO_CASE] if video_locale else [])
    grant = signed.launch(cases=cases)
    assert grant.includes_video == bool(video_locale)
    monkeypatch.setattr(settings, "creative_video_enabled", grant.includes_video)
    password = token_hex(24)
    plan = case.seed(test_engine, grant, hash_password(password))
    monkeypatch.setattr(settings, "auth_trusted_origin", case.ORIGIN)
    started = []

    def db():
        with Session(test_engine) as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_db, db)
    files = case.frontend_files(grant.approval.root)[1]
    with TestClient(case.private_app(grant, files), base_url=case.ORIGIN, client=("127.0.0.1", 50210)) as client:
        assert client.get("/").content == b"reviewed test UI"
        assert client.get("/https.pem").status_code == 404
        assert client.post("/api/v1/auth/register").status_code == 403
        path = f"/api/v1/campaigns/{grant.campaign}/creative"
        assert client.get(path+"-plans").status_code == 401
        client.headers["Origin"] = case.ORIGIN
        response = client.post("/api/v1/auth/login", json={"email": "owner@browser.example.test", "password": password},
                               headers={"X-MarketPilot-Login": "1"})
        assert response.status_code == 200
        client.headers["X-Business-ID"] = str(grant.business)
        options = {"plan_id": str(plan), "locale": "en", "ratio": "1:1"}
        assert queue(client, path, options).status_code == 403
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        [plan_data] = client.get(path+"-plans").json()
        assert plan_data["id"] == str(plan)
        assert plan_data["english_video_copy_available"] == bool(video_locale)
        if test_engine.dialect.name != "postgresql":
            return
        with test_engine.connect() as conn:
            system = conn.scalar(text("SELECT system_identifier::text FROM pg_catalog.pg_control_system()"))

        class Fake:
            profile = case.REAL_CONTAINER_CANDIDATE
            review = checked_review(system, test_engine.url.port)
            business_id = grant.business

            def generate(self, request, nonce, deadline, active, launching, cleanup):
                case.claim(test_engine, grant, plan, started[0], nonce)
                assert active()
                launching("creating", daemon_id="simulated")
                enter_container(launching)
                cleanup("stopping")
                cleanup("stopped")
                return BackgroundFrame(b"\x22"*RGB_BYTES)

        fake = Fake()
        videos = []
        monkeypatch.setattr(creative, "admit", case.admission(grant, plan, fake, creative.admit, started.append, videos.append))
        assert queue(client, path, dict(options, ratio="9:16")).status_code == 403
        assert queue(client, path, options).status_code == 202
        assert queue(client, path, options).status_code == 409
        assert len(started) == 1
        assert creative.process_one(test_engine, store, container=fake)
        [draft] = client.get(path+"-variants").json()
        assert draft["review_status"] == "draft"
        media = f"/api/v1/businesses/{grant.business}/creative-assets/{draft['asset_id']}/media"
        png = client.get(media).content
        assert png.startswith(b"\x89PNG") and len(png) <= 1024**2
        assert int.from_bytes(png[16:20], "big") == int.from_bytes(png[20:24], "big") == 512
        video = dict(options, duration_seconds=10, locale=video_locale or "en", input_asset_id=draft["asset_id"])
        assert queue(client, path, video).status_code == 403
        result = client.patch(path+f"-variants/{draft['id']}/review",
                              json={"decision": "approved", "expected_version": draft["review_version"]})
        assert result.status_code == 200
        if not video_locale:
            assert queue(client, path, video).status_code == 403
            assert not videos
            return
        for change in ({"input_asset_id": None}, {"input_asset_id": str(uuid4())}, {"duration_seconds": 11}):
            assert queue(client, path, {**video, **change}).status_code == 403
        assert queue(client, path, video).status_code == 202
        assert queue(client, path, video).status_code == 409
        assert queue(client, path, options).status_code == 409
        assert len(started) == len(videos) == 1
        if os.environ.get("MARKETPILOT_TEST_VIDEO") != "1":
            return
        assert creative.process_one(test_engine, store)
        movie, image = client.get(path+"-variants").json()
        assert movie["review_status"] == "draft" and image["review_status"] == "approved"
        movie_url = media.replace(draft["asset_id"], movie["asset_id"])
        assert client.get(movie_url, headers={"Range": "bytes=0-15"}).status_code == 206
        review = path + f"-variants/{movie['id']}/review"
        assert client.patch(review, json={"decision": "approved", "expected_version": 1}).status_code == 409
        assert client.patch(review, json={"decision": "approved", "expected_version": 0}).status_code == 200
