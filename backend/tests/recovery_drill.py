"""Explicit destructive-on-disposable recovery rehearsal. See deploy/pilot/RECOVERY.md."""

from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import subprocess
from uuid import uuid4

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
import pytest
from psycopg.errors import InsufficientPrivilege
from sqlalchemy import create_engine, select
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from app.api.dependencies.auth import SESSION_COOKIE_NAME
from app.api.v1.auth import get_mail_keys
from app.core.config import settings
from app.core.database import Base, get_db, grant_pilot_audit_privileges
from app.core.mail_crypto import MailKeys
from app.core.recovery_guard import HOLD_QUERY, require_released_database
from app.core.security import hash_password
from app.creative_storage import LocalAssetStore, StorageError
from app.main import app
from app.models import AccountMailJob, Business, Campaign, GenerationQuotaState, GenerationReservation, Membership, User
from app.models.creative import objects
from app.services import auth, mail_outbox
from scripts import pilot_recovery as recovery
from scripts.creative_manifest import build_manifest, verify_manifest
from scripts.diagnostic_auth import DIAGNOSTIC_ORIGIN, seed_user, sign_in
from scripts.pilot_monitor import read_audit, summary


SOURCE_MARKER = "marketpilot-disposable-backup-source"
ACCOUNT_HEADERS = {"Origin": DIAGNOSTIC_ORIGIN, "X-MarketPilot-Account": "1"}
LOGIN_HEADERS = {"Origin": DIAGNOSTIC_ORIGIN, "X-MarketPilot-Login": "1"}
EMAIL = "restored-owner@example.test"


@pytest.fixture
def targets(monkeypatch):
    raw = os.environ.get("MARKETPILOT_RECOVERY_DRILL_CONFIG")
    if not raw:
        pytest.fail("Set MARKETPILOT_RECOVERY_DRILL_CONFIG for an explicitly disposable rehearsal")
    fixture = json.loads(raw)
    source = recovery.Target(recovery.PILOT, **{**fixture["source"], "passfile": Path(fixture["source"]["passfile"])})
    target = recovery.Target(recovery.REHEARSAL, **{**fixture["target"], "passfile": Path(fixture["target"]["passfile"])})
    assert source.system_id != target.system_id
    with source.connect() as connection:
        recovery.verify_identity(connection, source)
        assert connection.execute(HOLD_QUERY).fetchone()[0] == SOURCE_MARKER
        assert not connection.execute("SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace LIMIT 1").fetchone()
        assert {row[0] for row in connection.execute("SELECT datname FROM pg_database")} == {
            recovery.PILOT, "postgres", "template0", "template1",
        }
    with target.connect() as connection:
        recovery.verify_identity(connection, target)
        assert connection.execute(HOLD_QUERY).fetchone()[0] == recovery.DISPOSABLE_MARKER
    if containers := fixture.get("containers"):
        for endpoint in (source, target):
            name = containers[endpoint.database]
            assert re.fullmatch(r"marketpilot-drill-[a-f0-9]+-(source|target)", name)
            identity = subprocess.run(
                ["docker", "exec", name, "psql", "--no-password", "-At", "-U", endpoint.user, "-d", endpoint.database,
                 "-c", "SELECT system_identifier FROM pg_control_system()"],
                capture_output=True, text=True, check=True, timeout=10,
            )
            assert identity.stdout.strip() == endpoint.system_id

        def inside_container(tool, endpoint, *args):
            command = ["docker", "exec", "-i", containers[endpoint.database], tool,
                       "--no-password", "--username", endpoint.user]
            if tool == "pg_dump":
                command += ["--dbname", endpoint.database]
            return [*command, *args]

        monkeypatch.setattr(recovery, "pg_command", inside_container)
    if binary := os.environ.get("MARKETPILOT_TEST_OPENSSL"):
        monkeypatch.setattr(recovery, "openssl_command", lambda *args: [binary, *args])
    return source, target


def database_url(target):
    return URL.create("postgresql+psycopg", username=target.user, host="127.0.0.1", port=target.port,
                      database=target.database, query={"passfile": str(target.passfile), "sslmode": "disable"})


def test_encrypted_restoration_and_security_reconciliation(targets, tmp_path, monkeypatch, provider):
    source, target = targets
    source_url = database_url(source)
    monkeypatch.setattr(settings, "database_url", source_url.render_as_string(hide_password=False))
    monkeypatch.setattr(settings, "auth_trusted_origin", DIAGNOSTIC_ORIGIN)
    keys = MailKeys("fixture", {"fixture": bytes(range(32))})
    monkeypatch.setitem(app.dependency_overrides, get_mail_keys, lambda: keys)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    origin_engine = create_engine(source_url, hide_parameters=True)
    restored_engine = create_engine(database_url(target), hide_parameters=True)
    try:
        with Session(origin_engine) as db, db.begin():
            owner, old_password = seed_user(db, EMAIL)
            second_user, _ = seed_user(db, "unapproved@example.test")
            organization = Business(display_name="Synthetic Bakery")
            other = Business(display_name="Other workspace")
            db.add_all([organization, other])
            db.flush()
            db.add(Membership(business_id=organization.id, user_id=owner, role="owner"))
            db.add(Membership(business_id=organization.id, user_id=second_user, role="viewer"))
            db.add(Campaign(business_id=other.id, title="Other owner's campaign", objective="Separate workspace"))
            business_id = organization.id
        engine = origin_engine

        def database():
            with Session(engine) as db:
                yield db

        monkeypatch.setitem(app.dependency_overrides, get_db, database)
        tenant = {"X-Business-ID": str(business_id)}
        with TestClient(app, base_url=DIAGNOSTIC_ORIGIN, client=("127.0.0.1", 50000)) as client:
            sign_in(client, EMAIL, old_password)
            old_cookie = client.cookies[SESSION_COOKIE_NAME]
            created = client.post("/api/v1/campaigns", headers=tenant, json={
                "title": "Historical bakery campaign", "objective": "Encourage safe pickups", "language": "both",
            })
            assert created.status_code == 201
            campaign_id = created.json()["id"]
            generated = client.post(f"/api/v1/campaigns/{campaign_id}/generate-text", headers=tenant,
                                    json={"audience": "Local families"})
            assert generated.status_code == 201 and len(generated.json()["contents"]) == 2
            for _ in range(3):
                assert client.post("/api/v1/auth/password-reset/request", headers=ACCOUNT_HEADERS,
                                   json={"email": EMAIL}).status_code == 202

        class AmbiguousMail:
            def send(self, address, purpose, token):
                return "ambiguous"

        assert mail_outbox.process_one(origin_engine, keys, AmbiguousMail())
        _, in_flight = mail_outbox.claim_one(origin_engine)
        assert mail_outbox.begin_dispatch(origin_engine, in_flight.job_id, in_flight.fence, in_flight.deadline)
        reserved = uuid4()
        with Session(origin_engine) as db, db.begin():
            pending = db.scalar(select(AccountMailJob).where(AccountMailJob.status == "queued"))
            _, old_link = keys.open(pending.id, pending.purpose, pending.token_digest, pending.key_version, pending.ciphertext)
            now = auth.utc_now()
            db.add(GenerationReservation(
                id=reserved, user_id=owner, business_id=business_id, charge_microusd=11,
                reserved_at=now, review_after=now,
                window_start=now.replace(hour=0, minute=0, second=0, microsecond=0),
            ))
            db.get(GenerationQuotaState, 1).spent_microusd += 11

        media_root = tmp_path / "synthetic-source-media"
        media_root.mkdir(mode=0o700)
        source_media = LocalAssetStore(media_root)
        blob_id = uuid4()
        fixture = recovery.ROOT / "backend" / "app" / "creative_fixtures" / "demo.png"
        media_digest, media_size = source_media.put(blob_id, fixture.read_bytes())
        rows = [(blob_id, media_digest, media_size)]
        manifest = build_manifest(rows, source_media)
        with origin_engine.begin() as connection:
            connection.execute(objects.insert().values(
                id=blob_id, business_id=business_id, campaign_id=campaign_id, state="sealed",
                digest=media_digest, size=media_size, created_at=auth.utc_now(),
            ))

        cert, key, archive = (tmp_path / name for name in ("fixture.crt", "fixture.key", "pilot.cms.backup"))
        subprocess.run(recovery.openssl_command(
            "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=synthetic-recovery-drill",
            "-out", str(cert), "-keyout", str(key),
        ), capture_output=True, check=True, timeout=20)
        receipt = recovery.backup(source, archive, cert)
        with origin_engine.begin() as connection:
            connection.exec_driver_sql("CREATE ROLE marketpilot_audit_fixture NOLOGIN")
            connection.exec_driver_sql("GRANT SELECT, INSERT, UPDATE, DELETE ON public.security_audit_events "
                                       "TO marketpilot_audit_fixture")
            grant_pilot_audit_privileges(connection, runtime_role="marketpilot_audit_fixture")
        with source.connect() as connection:
            observer_setup = recovery.ROOT / "deploy" / "pilot" / "observer.sql"
            connection.execute(observer_setup.read_text(encoding="utf-8"))
            with connection.transaction():
                connection.execute("SET LOCAL ROLE marketpilot_audit_fixture")
                connection.execute("""
                    INSERT INTO public.security_audit_events (id, action, outcome, occurred_at)
                    VALUES (gen_random_uuid(), 'login', 'denied', clock_timestamp())
                """)
            for statement in ("SELECT id FROM public.security_audit_events", "DELETE FROM public.security_audit_events"):
                with pytest.raises(InsufficientPrivilege), connection.transaction():
                    connection.execute("SET LOCAL ROLE marketpilot_audit_fixture")
                    connection.execute(statement)
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute("SET LOCAL ROLE marketpilot_observer")
                recovery.verify_identity(connection, source.__class__(
                    source.database, source.port, "marketpilot_observer", source.system_id, source.passfile,
                ))
                metrics = summary(connection, receipt, source.system_id)
                assert metrics["database"] == "ready"
                assert {"mail_ambiguous", "generation_unresolved"} <= set(metrics["alerts"])
                assert str(owner) not in str(metrics) and str(business_id) not in str(metrics)
                assert any(event["actor_user_id"] == owner for event in read_audit(connection, 10))
            with pytest.raises(InsufficientPrivilege), connection.transaction():
                connection.execute("SET LOCAL ROLE marketpilot_observer")
                connection.execute("SELECT ciphertext FROM public.account_mail_outbox")
        ciphertext = archive.read_bytes()
        assert sha256(ciphertext).hexdigest() == receipt["sha256"]
        assert b"Historical bakery campaign" not in ciphertext and old_link.encode() not in ciphertext
        bad = tmp_path / "corrupt.cms.backup"
        damaged = bytearray(ciphertext)
        damaged[-8] ^= 1
        bad.write_bytes(damaged)
        with pytest.raises(ValueError, match="integrity"):
            recovery.restore(target, bad, receipt["sha256"], source.system_id, cert, key)
        with pytest.raises(ValueError, match="archive tool"):
            recovery.restore(target, bad, sha256(damaged).hexdigest(), source.system_id, cert, key)
        with target.connect() as connection:
            assert connection.execute(HOLD_QUERY).fetchone()[0] == recovery.DISPOSABLE_MARKER

        # Simulate changes after the snapshot. The archive alone cannot reconstruct these decisions.
        with Session(origin_engine) as db, db.begin():
            old_user = db.get(User, owner)
            old_user.password_hash = hash_password(token_urlsafe(24))
            db.get(User, second_user).disabled_at = auth.utc_now()
            db.delete(db.get(Membership, (business_id, second_user)))

        recovered = recovery.restore(target, archive, receipt["sha256"], source.system_id, cert, key)
        assert recovered["revision"] == recovery.REVISION and recovered["rows"] == receipt["rows"]
        assert recovered["spent_microusd"] == receipt["spent_microusd"] == 12
        assert recovered["unresolved_reservations"] == 1 and recovered["recovery_hold"]
        assert recovered["revoked_sessions"] == 1 and recovered["invalidated_links"] == 3
        assert recovered["disabled_users"] == 2 and recovered["held_mail"] == 2
        with restored_engine.connect() as connection:
            assert connection.execute(select(objects.c.state).where(objects.c.id == blob_id)).scalar_one() == "unverified"
        target_media_root = tmp_path / "synthetic-restored-media"
        target_media_root.mkdir(mode=0o700)
        target_media = LocalAssetStore(target_media_root)
        with pytest.raises(StorageError):
            verify_manifest(rows, target_media, manifest)
        target_media.put(blob_id, source_media.read(blob_id, media_digest, media_size))
        verify_manifest(rows, target_media, manifest)
        with target.connect() as connection:
            assert connection.execute("""
                SELECT count(*) FROM public.security_audit_events WHERE action = 'restore_invalidation'
            """).fetchone() == (1,)
        with target.connect() as connection, pytest.raises(ValueError, match="ledger counter"), connection.transaction():
            connection.execute("UPDATE public.generation_quota_state SET spent_microusd = 0")
            recovery.inventory(connection)
        with restored_engine.connect() as connection:
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        with pytest.raises(ValueError, match="marked disposable"):
            recovery.restore(target, archive, receipt["sha256"], source.system_id, cert, key)
        with restored_engine.connect() as connection, pytest.raises(RuntimeError, match="recovery hold"):
            require_released_database(connection)
        assert not mail_outbox.claim_one(restored_engine)[0]

        engine = restored_engine
        # The test client bypasses pilot startup only to prove invalidation separately from the database hold.
        with TestClient(app, base_url=DIAGNOSTIC_ORIGIN, client=("127.0.0.1", 50000)) as restored:
            restored.cookies.set(SESSION_COOKIE_NAME, old_cookie)
            assert restored.get("/api/v1/auth/me").status_code == 401
            assert restored.post("/api/v1/auth/login", headers=LOGIN_HEADERS,
                                 json={"email": EMAIL, "password": old_password}).status_code == 401
            fresh_password = token_urlsafe(24)
            with Session(restored_engine) as db, db.begin():
                approved = db.get(User, owner)
                approved.password_hash = hash_password(fresh_password)
                approved.disabled_at = None
                db.delete(db.get(Membership, (business_id, second_user)))
                assert db.get(User, second_user).disabled_at is not None
                assert db.get(GenerationReservation, reserved).released_at is None
                jobs = db.scalars(select(AccountMailJob)).all()
                assert sorted(job.status for job in jobs) == ["ambiguous", "ambiguous", "cancelled"]
                assert all(job.ciphertext is None for job in jobs)
            restored.cookies.set(SESSION_COOKIE_NAME, old_cookie)
            assert restored.get("/api/v1/auth/me").status_code == 401
            assert restored.post("/api/v1/auth/password-reset/confirm", headers=ACCOUNT_HEADERS, json={
                "email": EMAIL, "token": old_link, "password": fresh_password,
            }).status_code == 400
            sign_in(restored, EMAIL, fresh_password)
            campaigns = restored.get("/api/v1/campaigns", headers=tenant).json()
            assert [record["id"] for record in campaigns] == [campaign_id]
            historic = restored.get(f"/api/v1/campaigns/{campaign_id}/contents", headers=tenant).json()
            assert len(historic) == 2
            generated_again = restored.post(f"/api/v1/campaigns/{campaign_id}/generate-text", headers=tenant,
                                             json={"audience": "Local families"})
            assert generated_again.status_code == 201 and len(generated_again.json()["contents"]) == 2
        with Session(restored_engine) as db:
            assert db.get(GenerationQuotaState, 1).spent_microusd == receipt["spent_microusd"] + 1
            assert db.get(GenerationReservation, reserved).released_at is None
    finally:
        origin_engine.dispose()
        restored_engine.dispose()
