"""Real API/storage and fake transport coverage for the separate mail worker."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path
import smtplib
import subprocess
import sys
from threading import Barrier, Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

from alembic import command
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.api.v1.auth import get_mail_keys
from app.core.config import AuthSMTP, settings
from app.core.database import get_db, grant_pilot_mail_privileges
from app.core.mail_crypto import InvalidEnvelope, MailKeys, MailUnavailable, _validate_pilot_file, load_mail_keys
from app.core.security import hash_password
from app.main import app
from app.models import AccountActionToken, AccountMailJob, User
from app.services import account_mail, auth, mail_outbox


EMAIL = "Cairo.Owner@Example.Test"
ORIGIN = "https://pilot.example.test"
HEADERS = {"Origin": ORIGIN, "X-MarketPilot-Account": "1"}
REQUEST = "/api/v1/auth/password-reset/request"
CONFIRM = "/api/v1/auth/password-reset/confirm"
PASSWORD = "synthetic new account passphrase"
KEYS = MailKeys("test-v1", {"test-v1": bytes(range(32))})


class InterruptedWorker(BaseException):
    """Simulate loss of a process without exception handling or acknowledgement."""


@pytest.fixture
def storage(request):
    fixture = "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    config, engine = request.getfixturevalue(fixture)
    command.upgrade(config, "head")
    return config, engine


@pytest.fixture
def clock(monkeypatch):
    now = [datetime(2031, 1, 1, tzinfo=timezone.utc)]
    monkeypatch.setattr(auth, "utc_now", lambda: now[0])
    monkeypatch.setattr(mail_outbox, "database_now", lambda db: now[0])
    return now


def user(engine, *, verified=True):
    with Session(engine) as db, db.begin():
        db.add(User(
            email=EMAIL, email_normalized=EMAIL.casefold(), password_hash=hash_password(PASSWORD),
            email_verified_at=auth.utc_now() if verified else None,
        ))


@pytest.fixture
def browser(storage, clock, monkeypatch):
    _, engine = storage

    def database():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    monkeypatch.setitem(app.dependency_overrides, get_mail_keys, lambda: KEYS)
    monkeypatch.setattr(settings, "auth_trusted_origin", ORIGIN)
    return TestClient(app, base_url=ORIGIN, client=("192.0.2.20", 40000))


def request_link(browser, email=EMAIL, path=REQUEST):
    return browser.post(path, json={"email": email}, headers=HEADERS)


def rows(engine):
    with Session(engine) as db:
        return db.scalars(select(AccountMailJob).order_by(AccountMailJob.created_at, AccountMailJob.id)).all()


class Mailbox:
    def __init__(self, outcome="accepted"):
        self.messages = []
        self.outcome = outcome

    def send(self, recipient, purpose, token):
        self.messages.append((recipient, purpose, token))
        return self.outcome


def test_acceptance_commits_ciphertext_and_digest_before_worker_runs(storage, browser):
    _, engine = storage
    user(engine)
    response = request_link(browser)
    assert response.status_code == 202
    browser.close()
    engine.dispose()
    [job] = rows(engine)
    assert job.status == "queued" and job.attempts == 0
    mailbox = Mailbox()
    assert mail_outbox.process_one(engine, KEYS, mailbox)
    [(recipient, purpose, token)] = mailbox.messages
    assert (recipient, purpose) == (EMAIL, "reset_password")
    assert token not in response.text
    assert token.encode() not in job.ciphertext and EMAIL.encode() not in job.ciphertext
    with Session(engine) as db:
        assert db.scalar(select(AccountActionToken.digest)) == sha256(token.encode()).digest()
    assert rows(engine)[0].ciphertext is None and rows(engine)[0].status == "sent"


@pytest.mark.parametrize("stage", ["claim", "smtp", "accepted_before_ack", "retry_schedule"])
def test_interrupted_delivery_reclaims_only_after_lease_and_fences_old_claim(
    storage, browser, clock, monkeypatch, stage,
):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    messages = []
    original_finish = mail_outbox.finish

    class InterruptedMailbox:
        def send(self, recipient, purpose, token):
            messages.append((recipient, purpose, token))
            if stage == "smtp":
                raise InterruptedWorker
            return "accepted" if stage == "accepted_before_ack" else "retry"

    if stage == "claim":
        attempted, old_claim = mail_outbox.claim_one(engine)
        assert attempted and old_claim
    elif stage == "retry_schedule":
        # Fail the retry UPDATE in a real transaction and require rollback to the previous lease.
        with event_context(engine, "before_cursor_execute", fail_queue_write):
            with pytest.raises(InterruptedWorker):
                mail_outbox.process_one(engine, KEYS, InterruptedMailbox())
    else:
        if stage == "accepted_before_ack":
            def interrupt(*args):
                raise InterruptedWorker

            monkeypatch.setattr(mail_outbox, "finish", interrupt)
        with pytest.raises(InterruptedWorker):
            mail_outbox.process_one(engine, KEYS, InterruptedMailbox())
        monkeypatch.setattr(mail_outbox, "finish", original_finish)

    [leased] = rows(engine)
    began = stage != "claim"
    assert leased.status == ("dispatching" if began else "sending")
    assert leased.attempts == int(began)
    assert not mail_outbox.claim_one(engine)[0]
    clock[0] += mail_outbox.LEASE
    attempted, recovered = mail_outbox.claim_one(engine)
    assert attempted
    if began:
        assert recovered is None
        [final] = rows(engine)
        assert final.status == "ambiguous" and final.attempts == 1 and final.ambiguous_at is not None
        assert final.ciphertext is None
        return
    assert recovered and recovered.fence != leased.claim_id
    mail_outbox.finish(engine, old_claim, "accepted")
    assert rows(engine)[0].claim_id == recovered.fence
    recipient, token = KEYS.open(recovered.job_id, recovered.purpose, recovered.digest, recovered.version, recovered.ciphertext)
    assert recipient == EMAIL and all(item[2] == token for item in messages)
    assert mail_outbox.begin_dispatch(engine, recovered.job_id, recovered.fence, recovered.deadline)
    mailbox = Mailbox()
    assert mailbox.send(recipient, recovered.purpose, token) == "accepted"
    mail_outbox.finish(engine, recovered, "accepted")
    [final] = rows(engine)
    assert final.status == "sent" and final.attempts == 1 and final.ambiguous_at is None
    confirmation = {"email": EMAIL, "token": token, "password": PASSWORD}
    assert browser.post(CONFIRM, json=confirmation, headers=HEADERS).status_code == 204
    assert browser.post(CONFIRM, json=confirmation, headers=HEADERS).status_code == 400


@contextmanager
def event_context(engine, name, listener):
    event.listen(engine, name, listener)
    try:
        yield
    finally:
        event.remove(engine, name, listener)


def fail_queue_write(_conn, _cursor, statement, *_args):
    if statement.startswith("UPDATE account_mail_outbox") and "next_attempt_at" in statement.partition(" WHERE ")[0]:
        raise InterruptedWorker


def test_storage_failure_same_for_known_and_unknown_and_rolls_back_token(storage, browser, caplog):
    _, engine = storage
    user(engine)

    def unavailable(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO account_mail_outbox"):
            raise OperationalError("synthetic sensitive queue diagnostic", {}, RuntimeError(EMAIL))

    with event_context(engine, "before_cursor_execute", unavailable):
        replies = [request_link(browser, address) for address in (EMAIL, "absent@example.test")]
    assert all(reply.status_code == 503 and reply.json() == {"detail": "Authentication unavailable."} for reply in replies)
    assert EMAIL not in caplog.text and "synthetic sensitive queue diagnostic" not in caplog.text
    assert rows(engine) == []
    with Session(engine) as db:
        assert db.scalar(select(AccountActionToken.digest)) is None


def test_registration_write_failure_rolls_back_account_and_token(storage, browser, monkeypatch):
    _, engine = storage
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [EMAIL])

    def unavailable(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO account_mail_outbox"):
            raise OperationalError("outbox unavailable", {}, RuntimeError())

    with event_context(engine, "before_cursor_execute", unavailable):
        assert request_link(browser, path="/api/v1/auth/register").status_code == 503
    with Session(engine) as db:
        assert db.scalar(select(User.id)) is None and db.scalar(select(AccountActionToken.digest)) is None


@pytest.mark.parametrize("key_data", [
    b"{}", b'{"active":"missing","keys":{}}',
    b'{"active":"first","active":"second","keys":{}}', b"x" * 8193,
])
def test_keyring_rejects_missing_or_invalid_material(tmp_path: Path, key_data):
    path = tmp_path / "keyring.json"
    path.write_bytes(key_data)
    with pytest.raises(MailUnavailable):
        load_mail_keys(path)
    with pytest.raises(MailUnavailable):
        load_mail_keys(None)


def test_pilot_rejects_an_ordinary_keyring_file(tmp_path):
    from base64 import urlsafe_b64encode
    import json

    path = tmp_path / "ordinary.json"
    keys = {"old": bytes(range(32)), "new": bytes(range(1, 33))}
    payload = {"active": "new", "keys": {
        version: urlsafe_b64encode(key).decode().rstrip("=") for version, key in keys.items()
    }}
    path.write_text(json.dumps(payload), encoding="ascii")
    with pytest.raises(MailUnavailable):
        load_mail_keys(path, pilot=True)
    ring = load_mail_keys(path)
    job = uuid4()
    token = "a" * 43
    digest = sha256(token.encode()).digest()
    old = MailKeys("old", keys)
    assert ring.open(job, "reset_password", digest, "old", old.seal(job, "reset_password", digest, EMAIL, token)) == (EMAIL, token)
    assert ring.active == "new"


@pytest.mark.parametrize(("mode", "owner", "group", "read_only", "valid"), [
    (0o100440, 0, 10001, True, True),
    (0o100400, 10001, 10001, True, True),
    (0o100444, 0, 10001, True, False),
    (0o100660, 10001, 10001, True, False),
    (0o100440, 0, 10002, True, False),
    (0o100400, 0, 10001, False, False),
    (0o100400, 10002, 10001, True, False),
    (0o120440, 0, 10001, True, False),
])
def test_pilot_keyring_permission_policy(mode, owner, group, read_only, valid):
    file = SimpleNamespace(st_mode=mode, st_uid=owner, st_gid=group)
    if valid:
        _validate_pilot_file(file, read_only, 10001, {10001})
    else:
        with pytest.raises(ValueError):
            _validate_pilot_file(file, read_only, 10001, {10001})


def test_envelope_cannot_be_reused_for_different_job_or_purpose():
    token = "a" * 43
    first = uuid4()
    digest = sha256(token.encode()).digest()
    ciphertext = KEYS.seal(first, "reset_password", digest, EMAIL, token)
    assert ciphertext != KEYS.seal(first, "reset_password", digest, EMAIL, token)
    for job, purpose in [(first, "verify_email"), (uuid4(), "reset_password")]:
        with pytest.raises(InvalidEnvelope):
            KEYS.open(job, purpose, digest, KEYS.active, ciphertext)


@pytest.mark.parametrize(("failure", "expected"), [
    (smtplib.SMTPDataError(450, b"synthetic transient reply"), "retry"),
    (smtplib.SMTPDataError(550, b"synthetic permanent reply"), "rejected"),
    (smtplib.SMTPServerDisconnected("synthetic reply lost"), "ambiguous"),
])
def test_transport_classifies_failures_without_logging_details(monkeypatch, caplog, failure, expected):
    from unittest.mock import Mock

    transport = Mock()
    transport.send_message.side_effect = failure
    monkeypatch.setattr(account_mail.smtplib, "SMTP_SSL", lambda *args, **kwargs: transport)
    config = AuthSMTP(host="relay.example.test", sender="sender@example.test", username="fixture", password="fixture")
    assert account_mail.SMTPAccountMailer(config, ORIGIN).send(EMAIL, "reset_password", "a" * 43) == expected
    assert str(failure) not in caplog.text and transport.close.called


def test_delayed_smtp_child_rejects_inherited_deadline_before_transport(monkeypatch):
    from io import BytesIO
    import json

    monkeypatch.setattr(settings, "app_env", "pilot")
    monkeypatch.setattr(settings, "pilot_process", "mail")
    monkeypatch.setattr(settings, "auth_mail_transport", "smtp")
    monkeypatch.setattr(settings, "auth_trusted_origin", ORIGIN)
    monkeypatch.setattr(account_mail.signal, "setitimer", lambda *args: pytest.fail("Expired transport armed"), raising=False)
    monkeypatch.setattr(account_mail, "time", lambda: 90)  # Wall clock moved backwards.
    monkeypatch.setattr(account_mail, "monotonic", lambda: 150)
    monkeypatch.setattr(account_mail, "load_smtp_file", lambda *args: pytest.fail("Expired transport started"))
    payload = [EMAIL, "reset_password", "a" * 43, str(uuid4()), str(uuid4()), 130, 140]
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(json.dumps(payload).encode("ascii"))))
    assert account_mail._smtp_child() == account_mail.OUTCOMES.index("retry")


def test_same_public_response_for_suppressed_requests(storage, browser):
    _, engine = storage
    user(engine)
    replies = [request_link(browser, address) for address in (EMAIL, "absent@example.test")]
    assert all(reply.status_code == 202 and reply.json() == replies[0].json() for reply in replies)
    [suppressed] = [job for job in rows(engine) if job.status == "suppressed"]
    assert suppressed.token_digest is None and suppressed.ciphertext is None


def test_crypto_failure_is_generic_for_eligible_and_suppressed_requests(storage, browser, monkeypatch, caplog):
    _, engine = storage
    user(engine)

    def unavailable(*args):
        raise RuntimeError("synthetic encryption failure")

    monkeypatch.setattr(MailKeys, "seal", unavailable)
    replies = [request_link(browser, address) for address in (EMAIL, "absent@example.test")]
    assert all(reply.status_code == 503 and reply.json() == {"detail": "Authentication unavailable."} for reply in replies)
    assert "synthetic encryption failure" not in caplog.text
    assert rows(engine) == []
    with Session(engine) as db:
        assert db.scalar(select(AccountActionToken.digest)) is None


def test_backoff_outcomes_and_expiry(storage, browser, clock):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    mailbox = Mailbox("retry")
    for attempt in range(1, mail_outbox.MAX_ATTEMPTS + 1):
        assert mail_outbox.process_one(engine, KEYS, mailbox)
        [job] = rows(engine)
        assert job.attempts == attempt
        if attempt < mail_outbox.MAX_ATTEMPTS:
            assert job.status == "queued" and not mail_outbox.process_one(engine, KEYS, mailbox)
            assert auth.as_utc(job.next_attempt_at) - clock[0] == timedelta(seconds=15 * 2 ** (attempt - 1))
            clock[0] = auth.as_utc(job.next_attempt_at)
    assert job.status == "failed" and job.ciphertext is None
    assert len({token for _, _, token in mailbox.messages}) == 1

    clock[0] += timedelta(seconds=1)
    assert request_link(browser).status_code == 202
    clock[0] += timedelta(seconds=settings.auth_reset_ttl_seconds)
    assert mail_outbox.process_one(engine, KEYS, mailbox)
    assert rows(engine)[-1].status == "expired" and rows(engine)[-1].ciphertext is None
    assert len(mailbox.messages) == mail_outbox.MAX_ATTEMPTS


def test_ambiguous_dispatch_is_quarantined_without_retry(storage, browser, clock):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    mailbox = Mailbox("ambiguous")
    assert mail_outbox.process_one(engine, KEYS, mailbox)
    clock[0] += mail_outbox.LEASE
    assert not mail_outbox.process_one(engine, KEYS, mailbox)
    [job] = rows(engine)
    assert job.status == "ambiguous" and job.attempts == len(mailbox.messages) == 1


def test_job_near_expiry_keeps_ciphertext_until_expiry(storage, browser, clock):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    [queued] = rows(engine)
    clock[0] = auth.as_utc(queued.expires_at) - timedelta(seconds=10)
    mailbox = Mailbox()
    assert mail_outbox.process_one(engine, KEYS, mailbox)
    assert rows(engine)[0].ciphertext == queued.ciphertext
    clock[0] += timedelta(seconds=10)
    assert mail_outbox.process_one(engine, KEYS, mailbox)
    assert rows(engine)[0].status == "expired" and rows(engine)[0].ciphertext is None
    assert not mailbox.messages


@pytest.mark.parametrize("problem", ["unknown-key", "corrupt", "disabled", "consumed"])
def test_worker_never_sends_invalid_jobs(storage, browser, problem, clock):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    ring = KEYS
    with Session(engine) as db, db.begin():
        if problem == "unknown-key":
            ring = MailKeys("next", {"next": bytes(range(1, 33))})
        if problem == "corrupt":
            db.scalar(select(AccountMailJob)).ciphertext = b"damaged synthetic envelope bytes"
        if problem == "disabled":
            db.scalar(select(User)).disabled_at = auth.utc_now()
        if problem == "consumed":
            db.scalar(select(AccountActionToken)).consumed_at = auth.utc_now()
    mailbox = Mailbox()
    assert mail_outbox.process_one(engine, ring, mailbox)
    [job] = rows(engine)
    assert not mailbox.messages
    assert job.status == {"unknown-key": "queued", "corrupt": "queued", "disabled": "cancelled", "consumed": "cancelled"}[problem]
    if problem in ("unknown-key", "corrupt"):
        assert job.ciphertext is not None and job.attempts == 0
    else:
        assert job.ciphertext is None
    if problem == "unknown-key":
        clock[0] = auth.as_utc(job.next_attempt_at)
        assert mail_outbox.process_one(engine, KEYS, mailbox) and len(mailbox.messages) == 1


def test_redemption_cancels_pending_sibling_tokens_and_erases_envelopes(storage, browser):
    _, engine = storage
    user(engine)
    mailbox = Mailbox()
    assert request_link(browser).status_code == 202
    assert mail_outbox.process_one(engine, KEYS, mailbox)
    assert request_link(browser).status_code == 202
    pending = next(job for job in rows(engine) if job.status == "queued")
    _, pending_token = KEYS.open(pending.id, pending.purpose, pending.token_digest, pending.key_version, pending.ciphertext)
    token = mailbox.messages[0][2]
    confirmation = {"email": EMAIL, "token": token, "password": PASSWORD}
    assert browser.post(CONFIRM, json=confirmation, headers=HEADERS).status_code == 204
    assert not mail_outbox.process_one(engine, KEYS, mailbox)
    assert {job.status for job in rows(engine)} == {"sent", "cancelled"}
    assert all(job.ciphertext is None for job in rows(engine))
    assert browser.post(CONFIRM, json={**confirmation, "token": pending_token}, headers=HEADERS).status_code == 400


@pytest.fixture
def postgres_only(request):
    if not request.config.getoption("--postgres-integration"):
        pytest.skip("Requires isolated PostgreSQL")


def test_contended_recovery_returns_before_lock_release_and_accepts_only_durable_work(postgres_only, storage, browser):
    _, engine = storage
    user(engine)
    entered = Event()

    def observe(_conn, _cursor, statement, *_args):
        if statement.startswith("SELECT users.") and "FOR UPDATE" in statement:
            entered.set()

    with event_context(engine, "before_cursor_execute", observe), ThreadPoolExecutor() as pool:
        with engine.begin() as conn:
            conn.execute(text("SELECT id FROM users FOR UPDATE")).all()
            started = monotonic()
            blocked = pool.submit(request_link, browser)
            assert entered.wait(2)
            assert blocked.result(2).status_code == 503
            assert monotonic() - started < 2.5
            assert request_link(browser, "absent@example.test").status_code == 202
            assert [job.status for job in rows(engine)] == ["suppressed"]
    assert request_link(browser).status_code == 202
    assert {job.status for job in rows(engine)} == {"queued", "suppressed"}


@pytest.mark.parametrize("change", ["reclaim", "redeem"])
def test_paused_preflight_cannot_begin_stale_dispatch(postgres_only, storage, browser, clock, change):
    _, engine = storage
    user(engine)
    early = Mailbox()
    if change == "redeem":
        assert request_link(browser).status_code == 202
        assert mail_outbox.process_one(engine, KEYS, early)
    assert request_link(browser).status_code == 202
    reached, resume = Event(), Event()

    class PausedKeys:
        def open(self, *args):
            reached.set()
            assert resume.wait(5)
            return KEYS.open(*args)

    stale, replacement = Mailbox(), Mailbox()
    with ThreadPoolExecutor() as pool:
        running = pool.submit(mail_outbox.process_one, engine, PausedKeys(), stale)
        try:
            assert reached.wait(3)
            if change == "reclaim":
                clock[0] += mail_outbox.LEASE
                assert mail_outbox.process_one(engine, KEYS, replacement)
            else:
                reply = browser.post(CONFIRM, json={
                    "email": EMAIL, "token": early.messages[0][2], "password": PASSWORD,
                }, headers=HEADERS)
                assert reply.status_code == 204
        finally:
            resume.set()
        assert running.result(5)
    assert not stale.messages
    assert len(replacement.messages) == (change == "reclaim")


@pytest.mark.parametrize("locked", [False, True])
def test_expired_dispatch_cannot_ack_before_reclaim(postgres_only, storage, browser, clock, locked):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    _, claim = mail_outbox.claim_one(engine)
    assert mail_outbox.begin_dispatch(engine, claim.job_id, claim.fence, claim.deadline)
    entered = Event()

    def observe(_conn, _cursor, statement, *_args):
        if statement.startswith("SELECT account_mail_outbox.") and "FOR UPDATE" in statement:
            entered.set()

    if locked:
        with event_context(engine, "before_cursor_execute", observe), ThreadPoolExecutor() as pool:
            with engine.begin() as conn:
                conn.execute(text("SELECT id FROM account_mail_outbox FOR UPDATE")).all()
                finishing = pool.submit(mail_outbox.finish, engine, claim, "accepted")
                assert entered.wait(3)
                clock[0] += mail_outbox.LEASE
            finishing.result(5)
    else:
        clock[0] += mail_outbox.LEASE
        mail_outbox.finish(engine, claim, "accepted")
    [job] = rows(engine)
    assert job.status == "dispatching" and job.ciphertext is not None
    assert mail_outbox.claim_one(engine) == (True, None)
    assert rows(engine)[0].status == "ambiguous"


def test_competing_completions_cannot_overwrite_terminal_state(postgres_only, storage, browser):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    _, claim = mail_outbox.claim_one(engine)
    assert mail_outbox.begin_dispatch(engine, claim.job_id, claim.fence, claim.deadline)
    waiting = Barrier(2)

    def compete(outcome):
        waiting.wait(5)
        mail_outbox.finish(engine, claim, outcome)

    with ThreadPoolExecutor() as pool:
        completions = [pool.submit(compete, outcome) for outcome in ("accepted", "rejected")]
        for future in completions:
            future.result(5)
    [job] = rows(engine)
    assert job.status in ("sent", "failed") and job.attempts == 1 and job.ciphertext is None
    mail_outbox.finish(engine, claim, "ambiguous")
    assert rows(engine)[0].status == job.status


def test_concurrent_workers_do_not_hold_database_resources_during_send(postgres_only, storage, browser):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    entered, release = Event(), Event()

    class HeldMailbox(Mailbox):
        def send(self, recipient, purpose, token):
            with engine.begin() as connection:
                connection.execute(text("SELECT id FROM account_mail_outbox FOR UPDATE NOWAIT")).all()
            entered.set()
            assert release.wait(8)
            return super().send(recipient, purpose, token)

    first, second = HeldMailbox(), Mailbox()
    other_engine = create_engine(engine.url, hide_parameters=True)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            running = workers.submit(mail_outbox.process_one, engine, KEYS, first)
            try:
                assert entered.wait(8)
                assert not workers.submit(mail_outbox.process_one, other_engine, KEYS, second).result(5)
                assert rows(engine)[0].attempts == 1
            finally:
                release.set()
            assert running.result(5)
    finally:
        other_engine.dispose()
    assert len(first.messages) == 1 and not second.messages and rows(engine)[0].status == "sent"


def test_concurrent_registration_creates_one_account_and_one_deliverable_job(
    postgres_only, storage, browser, monkeypatch,
):
    _, engine = storage
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [EMAIL])
    competing = TestClient(app, base_url=ORIGIN, client=("192.0.2.21", 40000))
    waiting = Barrier(2)

    def synchronize(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO users"):
            waiting.wait(6)

    with event_context(engine, "before_cursor_execute", synchronize), ThreadPoolExecutor(2) as pool:
        pending = [pool.submit(request_link, visitor, EMAIL, "/api/v1/auth/register") for visitor in (browser, competing)]
        replies = [future.result(10) for future in pending]
    assert all(reply.status_code == 202 and reply.json() == replies[0].json() for reply in replies)
    assert {job.status for job in rows(engine)} == {"queued", "suppressed"}
    with Session(engine) as db:
        assert len(db.scalars(select(User.id)).all()) == len(db.scalars(select(AccountActionToken.digest)).all()) == 1


def test_real_api_process_exits_after_http_acceptance(postgres_only, storage):
    _, engine = storage
    user(engine)
    child = r"""
import os
from unittest.mock import patch
from pydantic_settings import DotEnvSettingsSource
with patch.object(DotEnvSettingsSource, "_load_env_vars", return_value={}):
    from app.main import app
    from app.api.v1.auth import get_mail_keys
    from app.core.mail_crypto import MailKeys
from fastapi.testclient import TestClient
app.dependency_overrides[get_mail_keys] = lambda: MailKeys("test-v1", {"test-v1": bytes(range(32))})
reply = TestClient(app, base_url="https://pilot.example.test", client=("192.0.2.20", 40000)).post(
    "/api/v1/auth/password-reset/request", json={"email":"Cairo.Owner@Example.Test"},
    headers={"Origin":"https://pilot.example.test","X-MarketPilot-Account":"1"})
os._exit(77 if reply.status_code == 202 else 78)
"""
    result = subprocess.run([sys.executable, "-c", child], timeout=20, capture_output=True, env={
        **os.environ, "APP_ENV": "development", "DATABASE_URL": engine.url.render_as_string(hide_password=False),
        "AUTH_TRUSTED_ORIGIN": ORIGIN, "AUTH_REGISTRATION_ENABLED": "false",
        "GEMINI_API_KEY": "",
    })
    assert result.returncode == 77
    assert rows(engine)[0].status == "queued"
    mailbox = Mailbox()
    assert mail_outbox.process_one(engine, KEYS, mailbox) and len(mailbox.messages) == 1


@pytest.mark.parametrize("began", [False, True])
def test_terminated_worker_process_respects_dispatch_state(postgres_only, storage, browser, clock, began):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    child = """
import os, sys
from datetime import datetime, timezone
from unittest.mock import patch
from pydantic_settings import DotEnvSettingsSource
with patch.object(DotEnvSettingsSource, "_load_env_vars", return_value={}):
    from app.core.database import engine
    from app.services import mail_outbox
mail_outbox.database_now = lambda db: datetime(2031, 1, 1, tzinfo=timezone.utc)
_, claim = mail_outbox.claim_one(engine)
assert claim is not None
if sys.argv[1] == "dispatch":
    assert mail_outbox.begin_dispatch(engine, claim.job_id, claim.fence, claim.deadline)
print("ready", flush=True)
sys.stdin.read(1)
"""
    with subprocess.Popen([sys.executable, "-c", child, "dispatch" if began else "preflight"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={
        **os.environ, "APP_ENV": "development", "DATABASE_URL": engine.url.render_as_string(hide_password=False),
        "AUTH_REGISTRATION_ENABLED": "false", "GEMINI_API_KEY": "",
    }) as process, ThreadPoolExecutor() as pool:
        try:
            assert pool.submit(process.stdout.readline).result(8).strip() == b"ready"
            clock[0] += mail_outbox.LEASE
            replacement = Mailbox()
            assert mail_outbox.process_one(engine, KEYS, replacement)
            assert process.poll() is None
            assert len(replacement.messages) == (not began)
        finally:
            process.kill()
            process.wait(5)
    assert rows(engine)[0].status == ("ambiguous" if began else "sent")


def test_mail_role_grants_allow_queue_and_deny_unrelated_resources(postgres_only, storage, browser):
    _, engine = storage
    user(engine)
    assert request_link(browser).status_code == 202
    with engine.connect() as connection:
        transaction = connection.begin()
        schema = connection.scalar(text("SELECT current_schema()"))
        assert schema.startswith("marketpilot_it_")
        quote = connection.dialect.identifier_preparer.quote_identifier
        role = f"mail_check_{uuid4().hex}"
        try:
            connection.execute(text(f"CREATE ROLE {quote(role)} NOLOGIN"))
            connection.execute(text(f"GRANT USAGE ON SCHEMA {quote(schema)} TO {quote(role)}"))
            grant_pilot_mail_privileges(connection, runtime_role=role, mail_role=role)
            connection.execute(text(f"SET LOCAL ROLE {quote(role)}"))
            assert connection.execute(text("SELECT id FROM account_mail_eligible")).scalar() is not None
            assert connection.execute(text("SELECT status FROM account_mail_outbox FOR UPDATE SKIP LOCKED")).scalar() == "queued"
            assert connection.execute(text("UPDATE account_mail_outbox SET attempts = attempts")).rowcount == 1
            for query in ("SELECT email FROM users", "UPDATE users SET disabled_at = NULL", "SELECT * FROM campaigns",
                          "SELECT * FROM account_action_tokens", "SELECT * FROM auth_sessions",
                          "DELETE FROM account_mail_outbox", "UPDATE account_mail_outbox SET token_digest = NULL"):
                with pytest.raises(ProgrammingError), connection.begin_nested():
                    connection.execute(text(query))
        finally:
            transaction.rollback()
