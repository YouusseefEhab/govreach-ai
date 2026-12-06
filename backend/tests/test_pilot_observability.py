from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

from alembic import command
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core import readiness
from app.core.recovery_guard import PILOT_SCHEMA_REVISION
from app.main import app
from app.models import AuthSession, Business, Membership, SecurityAuditEvent
from app.services import security_audit
from scripts.diagnostic_auth import DIAGNOSTIC_ORIGIN
from scripts.pilot_monitor import backup_age, read_audit, summary


@pytest.fixture
def test_engine(request):
    fixture = "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    config, engine = request.getfixturevalue(fixture)
    command.upgrade(config, "head")
    return engine


def test_readiness_is_minimal_and_detects_revision_mismatch(test_engine, monkeypatch):
    monkeypatch.setattr(readiness, "engine", test_engine)
    probe = TestClient(app)
    assert probe.get("/ready").json() == {"status": "ready"}
    with test_engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'obsolete'"))
    result = probe.get("/ready")
    assert result.status_code == 503
    assert result.json() == {"status": "unavailable"}
    assert result.headers["Cache-Control"] == "no-store"
    assert probe.get("/health").json() == {"status": "healthy"}


def test_readiness_never_reveals_database_failure(monkeypatch):
    broken = Mock()
    broken.connect.side_effect = OperationalError(None, None, Exception("private connection information"))
    monkeypatch.setattr(readiness, "engine", broken)
    result = TestClient(app).get("/ready")
    assert result.status_code == 503 and result.json() == {"status": "unavailable"}


def test_readiness_respects_recovery_hold(monkeypatch):
    connection = Mock()
    connection.dialect.name = "postgresql"
    connection.execute.return_value.scalars.return_value.all.return_value = [PILOT_SCHEMA_REVISION]
    connection.scalar.return_value = "marketpilot-recovery-hold:private-marker"
    engine = Mock()
    engine.connect.return_value.__enter__ = Mock(return_value=connection)
    engine.connect.return_value.__exit__ = Mock(return_value=False)
    connection.begin.return_value.__enter__ = Mock()
    connection.begin.return_value.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(readiness, "engine", engine)
    result = TestClient(app).get("/ready")
    assert result.status_code == 503 and result.json() == {"status": "unavailable"}
    assert str(connection.execute.call_args_list[0].args[0]).endswith("REPEATABLE READ, READ ONLY")


def test_private_audit_records_exact_fields_and_no_public_reader(client, test_engine, provider):
    failed = client.post(
        "/api/v1/auth/login", headers={"Origin": DIAGNOSTIC_ORIGIN, "X-MarketPilot-Login": "1"},
        json={"email": "unknown-observer@example.test", "password": "private synthetic input"},
    )
    assert failed.status_code == 401
    campaign = client.post("/api/v1/campaigns", json={"title": "Private title", "objective": "Private objective"}).json()
    generated = client.post(
        f"/api/v1/campaigns/{campaign['id']}/generate-text", json={"audience": "Private audience"},
    )
    assert generated.status_code == 201
    draft = generated.json()["contents"][0]
    assert client.patch(f"/api/v1/contents/{draft['id']}", json={"review_status": "approved"}).status_code == 200
    assert client.get("/api/v1/audit").status_code == 404
    assert client.post("/api/v1/auth/logout").status_code == 204
    with Session(test_engine) as session:
        rows = session.scalars(select(SecurityAuditEvent).order_by(SecurityAuditEvent.occurred_at)).all()
        assert [(row.action, row.outcome) for row in rows[:4]] == [
            ("login", "success"), ("membership_created", "success"), ("login", "denied"),
            ("content_approved", "success"),
        ]
        assert sorted((row.action, row.outcome) for row in rows[4:]) == [
            ("logout", "success"), ("sessions_revoked", "success"),
        ]
        assert rows[2].actor_user_id is None and rows[2].business_id is None
        assert rows[0].actor_user_id == rows[1].actor_user_id == rows[3].actor_user_id == rows[4].actor_user_id
        assert rows[1].business_id == rows[3].business_id == UUID(client.headers["X-Business-ID"])
        assert set(SecurityAuditEvent.__table__.columns.keys()) == {
            "id", "actor_user_id", "business_id", "action", "outcome", "occurred_at",
        }
        if test_engine.dialect.name == "postgresql":
            session.execute(text("UPDATE memberships SET role = 'editor'"))
            session.commit()
            assert session.scalar(select(SecurityAuditEvent.business_id).where(
                SecurityAuditEvent.action == "membership_changed",
            )) == rows[1].business_id


def test_critical_write_rolls_back_when_audit_is_unavailable(client, test_engine, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OperationalError(None, None, Exception("private diagnostic"))

    monkeypatch.setattr(security_audit, "append", unavailable)
    result = client.post("/api/v1/businesses", json={"display_name": "Should roll back"})
    assert result.status_code == 503 and "private diagnostic" not in result.text
    assert client.post("/api/v1/auth/logout").status_code == 503
    with Session(test_engine) as session:
        assert session.scalar(select(Business).where(Business.display_name == "Should roll back")) is None
        assert session.scalars(select(Membership)).one().role == "owner"
        assert session.scalars(select(AuthSession)).one().revoked_at is None


def test_noncritical_audit_loss_logs_only_fixed_warning(client, monkeypatch, caplog):
    def unavailable(*args, **kwargs):
        raise OperationalError(None, None, Exception("private diagnostic"))

    monkeypatch.setattr(security_audit, "append", unavailable)
    # Alembic's logging configuration runs in the fixture process, separately in production.
    monkeypatch.setattr(security_audit.logger, "disabled", False)
    response = client.post(
        "/api/v1/auth/login", headers={"Origin": DIAGNOSTIC_ORIGIN, "X-MarketPilot-Login": "1"},
        json={"email": "unrecognized@example.test", "password": "private synthetic input"},
    )
    assert response.status_code == 401
    assert "Security audit denial could not be recorded" in caplog.text
    assert "private diagnostic" not in caplog.text and "unrecognized" not in caplog.text


def test_summary_alerts_and_audit_field_bounds():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    receipt = {"snapshot_utc": (now - timedelta(hours=2)).isoformat(), "source_system_id": "42",
               "sha256": "a" * 64, "revision": PILOT_SCHEMA_REVISION}
    assert backup_age(receipt, now, "another-cluster") is None
    assert backup_age({**receipt, "snapshot_utc": str(now + timedelta(seconds=1))}, now, "42") is None
    connection = Mock()
    connection.execute.side_effect = [
        Mock(fetchone=Mock(return_value=("private marker",))),
        Mock(fetchall=Mock(return_value=[(PILOT_SCHEMA_REVISION,)])),
        Mock(fetchone=Mock(return_value=(now,))),
        Mock(fetchone=Mock(return_value=(None, now - timedelta(minutes=5), 1, 2))),
        Mock(fetchone=Mock(return_value=(3, 1))),
        Mock(fetchone=Mock(return_value=(10, 1))),
    ]
    report = summary(connection, receipt, "42")
    assert report["status"] == "alert"
    assert set(report["alerts"]) == {
        "backup_stale", "mail_backlog", "mail_failure", "mail_ambiguous",
        "generation_unresolved", "generation_quota", "auth_rate_limit",
    }
    assert report["backup_age_seconds"] == 7200 and "private marker" not in str(report)
    assert report["mail_pending_age_seconds"] == 300 and report["mail_due_age_seconds"] == 0
    with pytest.raises(ValueError):
        read_audit(connection, 201)


def test_local_release_gate_cannot_turn_synthetic_evidence_into_go():
    path = Path(__file__).resolve().parents[2] / "scripts/check_pilot_release.py"
    spec = importlib.util.spec_from_file_location("check_pilot_release", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    good = module.release_report("a" * 40, "a" * 40, True)
    assert good["candidate"] == "PASS"
    assert good["decision"] == "NO-GO" and set(good["controls"].values()) == {"UNKNOWN"}
    assert module.release_report("a" * 40, "a" * 40, False)["candidate"] == "FAIL"
    assert module.release_report("a" * 40, None, None)["candidate"] == "UNKNOWN"
