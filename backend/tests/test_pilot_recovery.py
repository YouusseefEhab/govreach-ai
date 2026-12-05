from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
from threading import Event
from uuid import uuid4

from alembic import command
import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.mail_crypto import MailKeys
from app.core.recovery_guard import HOLD_PREFIX, require_released_database
from app.models import AccountActionToken, AccountMailJob, AuthRateLimitBucket, AuthSession, GenerationReservation
from app.services import accounts, auth, mail_outbox
from scripts.diagnostic_auth import seed_user
from scripts.pilot_recovery import PILOT, REHEARSAL, Target, backup, restore
from scripts.pilot_retention import prune_batch


def test_restore_refuses_developer_or_source_database_before_opening_archive(tmp_path):
    passfile = tmp_path / "operator-passfile"
    passfile.touch()
    with pytest.raises(ValueError, match="explicit pilot target"):
        Target("govreach", 5432, "test_operator", "101", passfile)
    source = Target(PILOT, 5432, "test_operator", "101", passfile)
    target = Target(REHEARSAL, 5433, "test_operator", "101", passfile)
    missing = tmp_path / "absent"
    for candidate in (source, target):
        with pytest.raises(ValueError, match="separate disposable"):
            restore(candidate, missing, "a" * 64, source.system_id, missing, missing)
    with pytest.raises(ValueError, match="dedicated pilot database"):
        backup(target, missing, missing)


def test_recovery_guard_refuses_hold_after_database_rename():
    class Connection:
        def scalar(self, query):
            return HOLD_PREFIX + "fixture"

    with pytest.raises(RuntimeError, match="recovery hold"):
        require_released_database(Connection())


@pytest.fixture
def retention_engine(request):
    if not request.config.getoption("--postgres-integration"):
        pytest.skip("Requires disposable PostgreSQL")
    config, engine = request.getfixturevalue("postgres_migration_db")
    command.upgrade(config, "head")
    return engine


def clean(engine, limit=5):
    with closing(engine.raw_connection()) as raw:
        return prune_batch(raw.driver_connection, limit)


def seed_retention(engine):
    now = auth.utc_now()
    old = now - timedelta(days=40)
    future = now + timedelta(hours=1)
    with Session(engine) as db, db.begin():
        user, password = seed_user(db, "owner@example.test")
        tokens = {name: sha256(name.encode()).digest() for name in ("evidence", "pending", "expired", "removable", "sent")}
        db.add_all(AccountActionToken(
            digest=digest, user_id=user, purpose="reset_password", created_at=old,
            expires_at=future if name == "pending" else old,
        ) for name, digest in tokens.items())
        db.add_all(AuthSession(
            id=uuid4(), user_id=user, token_digest=sha256(f"session-{n}".encode()).digest(),
            csrf_seed=bytes(32), created_at=old, idle_expires_at=old if n < 2 else future,
            absolute_expires_at=old if n < 2 else future,
        ) for n in range(3))
        db.add_all(AuthRateLimitBucket(
            key_digest=sha256(f"rate-{n}".encode()).digest(), attempts=1,
            expires_at=int((old if n < 2 else future).timestamp()),
        ) for n in range(3))
        db.add(GenerationReservation(
            id=uuid4(), user_id=user, business_id=uuid4(), window_start=old.replace(hour=0, minute=0, second=0, microsecond=0),
            reserved_at=old, review_after=old + timedelta(minutes=1), charge_microusd=3,
        ))
        db.flush()
        for key, status, expiry in (
            ("evidence", "ambiguous", old), ("pending", "queued", future), ("expired", "dispatching", old),
            ("sent", "sent", old),
        ):
            active = status in ("queued", "dispatching")
            db.add(AccountMailJob(
                id=uuid4(), token_digest=tokens[key], purpose="reset_password", status=status,
                attempts=1 if status != "queued" else 0, next_attempt_at=old, expires_at=expiry,
                created_at=old, updated_at=old, ambiguous_at=old if status == "ambiguous" else None,
                ciphertext=b"synthetic fixture" if active else None, key_version="fixture" if active else None,
                claim_id=uuid4() if status == "dispatching" else None,
                lease_expires_at=old if status == "dispatching" else None,
            ))
    return tokens, password


def test_retention_is_bounded_idempotent_and_preserves_ambiguous_and_quota_history(retention_engine):
    engine = retention_engine
    tokens, _ = seed_retention(engine)
    assert clean(engine, 1) == {"expired_mail": 1, "old_mail": 1, "old_tokens": 1, "old_sessions": 1, "old_rate_buckets": 1}
    assert clean(engine, 1) == {"expired_mail": 0, "old_mail": 0, "old_tokens": 1, "old_sessions": 1, "old_rate_buckets": 1}
    assert not any(clean(engine, 1).values())
    with Session(engine) as db:
        mail = {row.token_digest: row for row in db.scalars(select(AccountMailJob))}
        assert mail[tokens["pending"]].status == "queued" and mail[tokens["pending"]].ciphertext
        for name in ("evidence", "expired"):
            assert mail[tokens[name]].status == "ambiguous" and mail[tokens[name]].ambiguous_at is not None
            assert db.get(AccountActionToken, tokens[name]) is not None
        assert mail[tokens["expired"]].ciphertext is None
        assert db.get(AccountActionToken, tokens["removable"]) is None
        assert tokens["sent"] not in mail and db.get(AccountActionToken, tokens["sent"]) is None
        assert db.scalar(select(GenerationReservation)).released_at is None


def test_retention_skips_locked_expired_rows(retention_engine):
    engine = retention_engine
    seed_retention(engine)
    with Session(engine) as held, held.begin(), ThreadPoolExecutor() as workers:
        held.scalar(select(AuthSession).order_by(AuthSession.idle_expires_at).limit(1).with_for_update())
        assert workers.submit(clean, engine).result(4)["old_sessions"] == 1
    assert clean(engine)["old_sessions"] == 1


@pytest.mark.parametrize("operation", ["login", "redeem", "mail"])
def test_retention_during_active_account_and_mail_work(retention_engine, operation):
    engine = retention_engine
    _, password = seed_retention(engine)
    keys = MailKeys("fixture", {"fixture": bytes(range(32))})
    email = "owner@example.test"
    ready, release = Event(), Event()
    token = None
    if operation != "login":
        with Session(engine) as db:
            accounts.enqueue_action(db, keys, email, "reset_password")
            job = db.scalar(select(AccountMailJob).where(AccountMailJob.key_version == keys.active,
                                                         AccountMailJob.updated_at > auth.utc_now() - timedelta(minutes=1)))
            _, token = keys.open(job.id, job.purpose, job.token_digest, job.key_version, job.ciphertext)

    # Password flush occurs after redemption acquires the account and token locks.
    def before_write(_conn, _cursor, statement, *_args):
        if ((operation == "login" and statement.startswith("INSERT INTO auth_sessions"))
                or (operation == "redeem" and statement.startswith("UPDATE users"))):
            ready.set()
            assert release.wait(8)

    class FakeTransport:
        def send(self, address, purpose, link):
            ready.set()
            assert release.wait(8)
            return "accepted"

    def active():
        if operation == "mail":
            return mail_outbox.process_one(engine, keys, FakeTransport())
        with Session(engine) as db:
            if operation == "login":
                return auth.start_session(db, email, password)
            return accounts.confirm_action(db, email, token, "A synthetic replacement passphrase", "reset_password")

    # Put the active mail job first among valid queued work. The older valid fixture is
    # deliberately delayed so this request still processes the newly issued envelope.
    if operation == "mail":
        with Session(engine) as db, db.begin():
            db.scalar(select(AccountMailJob).where(AccountMailJob.ciphertext == b"synthetic fixture",
                                                   AccountMailJob.status == "queued")).next_attempt_at = (
                auth.utc_now() + timedelta(minutes=10)
            )
        # Cleanup can take care of the already-expired in-flight fixture before this worker claims.
        clean(engine)
    event.listen(engine, "before_cursor_execute", before_write)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            work = workers.submit(active)
            try:
                assert ready.wait(5)
                counts = workers.submit(clean, engine).result(5)
                if operation != "mail":
                    assert counts["old_sessions"] == 2
                else:
                    assert counts["expired_mail"] == 0
                    with Session(engine) as db:
                        assert db.scalar(select(AccountMailJob).where(AccountMailJob.status == "dispatching"))
            finally:
                release.set()
            work.result(5)
    finally:
        event.remove(engine, "before_cursor_execute", before_write)
