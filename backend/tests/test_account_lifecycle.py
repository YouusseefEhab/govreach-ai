from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Barrier, Event
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from alembic import command
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api.dependencies.auth import SESSION_COOKIE_NAME
from app.api.v1.auth import get_mail_keys
from app.core.config import AuthRateLimit, AuthSMTP, Settings, settings
from app.core.database import get_db
from app.core.mail_crypto import MailKeys
from app.core.security import hash_password, verify_password
from app.main import app
from app.models import AccountActionToken, AccountMailJob, AuthRateLimitBucket, AuthSession, User
from app.schemas.auth import AccountActionConfirmation, AccountEmailRequest
from app.services import account_mail, accounts, auth, mail_outbox, rate_limit


ORIGIN = "https://pilot.example.test"
EMAIL = "owner@example.test"
OTHER = "another@example.test"
PASSWORD = "a long original pilot passphrase"
NEW_PASSWORD = "a long replacement pilot passphrase"
HEADERS = {"Origin": ORIGIN, "X-MarketPilot-Account": "1"}
LOGIN_HEADERS = {"Origin": ORIGIN, "X-MarketPilot-Login": "1"}
BASE = "/api/v1/auth"


class FakeMailbox:
    def __init__(self):
        self.messages = []
        self.fail = False

    def send(self, address, purpose, token):
        self.messages.append((address, purpose, token))
        if self.fail:
            raise RuntimeError(f"Transport error for {address}: {token}")
        return "accepted"


@pytest.fixture
def lifecycle_engine(request):
    fixture = "postgres_migration_db" if request.config.getoption("--postgres-integration") else "migration_db"
    config, engine = request.getfixturevalue(fixture)
    command.upgrade(config, "head")
    return engine


@pytest.fixture
def clock(monkeypatch):
    now = Mock(return_value=datetime(2032, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(auth, "utc_now", now)
    monkeypatch.setattr(mail_outbox, "database_now", lambda db: now())
    return now


@pytest.fixture
def mailbox():
    return FakeMailbox()


@pytest.fixture
def keys():
    return MailKeys("synthetic-v1", {"synthetic-v1": bytes(range(32))})


@pytest.fixture
def client_at(lifecycle_engine, clock, mailbox, keys, monkeypatch):
    def database():
        with Session(lifecycle_engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    monkeypatch.setitem(app.dependency_overrides, get_mail_keys, lambda: keys)
    monkeypatch.setattr(settings, "auth_trusted_origin", ORIGIN)
    monkeypatch.setattr(settings, "auth_registration_enabled", False)
    monkeypatch.setattr(settings, "auth_pilot_emails", [])

    class DrainingClient(TestClient):
        def post(self, url, **kwargs):
            response = super().post(url, **kwargs)
            if response.status_code == 202:
                while mail_outbox.process_one(lifecycle_engine, keys, mailbox):
                    pass
            return response

    def client_for(ip="192.0.2.1"):
        return DrainingClient(app, base_url=ORIGIN, client=(ip, 50000))

    return client_for


@pytest.fixture
def client(client_at):
    with client_at() as browser:
        yield browser


def seed_user(engine, email=EMAIL, *, verified=True, disabled=False):
    with Session(engine) as db, db.begin():
        db.add(User(email=email, email_normalized=email.casefold(), password_hash=hash_password(PASSWORD),
                    email_verified_at=auth.utc_now() if verified else None, disabled_at=auth.utc_now() if disabled else None))


def post(client, path, body, headers=HEADERS):
    return client.post(f"{BASE}/{path}", json=body, headers=headers)


def login(client, email=EMAIL, password=PASSWORD):
    return post(client, "login", {"email": email, "password": password}, LOGIN_HEADERS)


def confirm(client, path, token, email=EMAIL, password=NEW_PASSWORD):
    return post(client, path, {"email": email, "token": token, "password": password})


def test_registration_defaults_closed_in_production_and_does_no_work(client, lifecycle_engine, mailbox, monkeypatch):
    monkeypatch.delenv("AUTH_REGISTRATION_ENABLED", raising=False)
    assert Settings(_env_file=None).auth_registration_enabled is False
    monkeypatch.setattr(settings, "auth_pilot_emails", [EMAIL])
    response = post(client, "register", {"email": EMAIL})
    assert response.status_code == 403 and response.json() == {"detail": "Registration is closed."}
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [])
    assert post(client, "register", {"email": EMAIL}).status_code == 403
    assert mailbox.messages == []
    with Session(lifecycle_engine) as db:
        assert db.scalar(select(User.id)) is None
        assert db.scalar(select(AccountActionToken.digest)) is None
        assert db.scalar(select(AuthRateLimitBucket.key_digest)) is None


def test_public_capability_enables_only_a_configured_pilot_on_its_https_origin(client, monkeypatch, tmp_path):
    path = BASE + "/capabilities"

    def capability(browser):
        response = browser.get(path)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
        return response.json()

    assert capability(client) == {"registration_enabled": False}
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [EMAIL])
    assert capability(client) == {"registration_enabled": False}
    import base64
    import json

    keyring = tmp_path / "keyring.json"
    keyring.write_text(json.dumps({"active": "test", "keys": {
        "test": base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("="),
    }}), encoding="ascii")
    monkeypatch.setattr(settings, "auth_mail_keyring_file", keyring)
    assert capability(client) == {"registration_enabled": True}
    with TestClient(app, base_url="http://pilot.example.test") as insecure:
        assert capability(insecure) == {"registration_enabled": False}
    with TestClient(app, base_url="https://elsewhere.example.test") as other_origin:
        assert capability(other_origin) == {"registration_enabled": False}

    operation = client.get("/openapi.json").json()["paths"][path]["get"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/AuthCapabilities")


def test_pilot_signup_is_allowlisted_and_mailbox_holder_chooses_first_password(client, lifecycle_engine, mailbox, monkeypatch):
    approved = "Owner@Example.Test"
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [approved])
    unknown = post(client, "register", {"email": OTHER})
    assert unknown.status_code == 202 and mailbox.messages == []
    assert post(client, "register", {"email": EMAIL, "password": PASSWORD}).status_code == 422
    eligible = post(client, "register", {"email": f" {EMAIL.upper()} "})
    assert (eligible.status_code, eligible.json()) == (unknown.status_code, unknown.json())
    assert eligible.headers["cache-control"] == "no-store" and "set-cookie" not in eligible.headers
    assert post(client, "register", {"email": EMAIL}).json() == eligible.json()
    [(address, purpose, token)] = mailbox.messages
    assert (address, purpose) == (approved, "verify_email") and token not in eligible.text
    with Session(lifecycle_engine) as db:
        account = db.scalar(select(User))
        assert (account.email, account.email_normalized) == (approved, EMAIL)
        assert account.email_verified_at is None and not verify_password(PASSWORD, account.password_hash)
        action = db.scalar(select(AccountActionToken))
        assert action.digest == sha256(token.encode()).digest() and action.consumed_at is None

    assert login(client).status_code == 401
    done = confirm(client, "verification/confirm", token)
    assert done.status_code == 204 and done.content == b"" and "set-cookie" not in done.headers
    assert confirm(client, "verification/confirm", token).status_code == 400
    assert login(client, password=NEW_PASSWORD).json()["user"]["email_verified_at"] is not None


@pytest.mark.parametrize(("path", "verified", "purpose"), [
    ("verification/request", False, "verify_email"),
    ("password-reset/request", True, "reset_password"),
])
def test_links_use_the_exact_stored_mailbox(client, lifecycle_engine, mailbox, path, verified, purpose):
    stored = "Owner@Example.Test"
    seed_user(lifecycle_engine, stored, verified=verified)
    response = post(client, path, {"email": EMAIL})
    assert response.status_code == 202
    [(recipient, action, _)] = mailbox.messages
    assert (recipient, action) == (stored, purpose)


def test_registration_collision_does_not_replace_existing_mailbox(client, lifecycle_engine, mailbox, monkeypatch):
    stored = "Owner@Example.Test"
    seed_user(lifecycle_engine, stored, verified=False)
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [EMAIL])

    duplicate = post(client, "register", {"email": EMAIL})
    assert duplicate.status_code == 202 and mailbox.messages == []
    with Session(lifecycle_engine) as db:
        [user] = db.scalars(select(User)).all()
        assert (user.email, user.email_normalized) == (stored, EMAIL)
        assert db.scalar(select(AccountActionToken.digest)) is None


@pytest.mark.parametrize("entries", [
    ["invalid-mailbox"], ["\u017fponsor@example.test"], ["Owner <owner@example.test>"],
    ["owner@example.test, another@example.test"], ["\"owner\"@example.test"],
    ["Owner@example.test", "owner@EXAMPLE.test"], [EMAIL, EMAIL],
])
def test_pilot_allowlist_rejects_unsafe_addresses_and_normalized_collisions(entries):
    with pytest.raises(ValidationError, match="auth_pilot_emails"):
        Settings(_env_file=None, auth_registration_enabled=True, auth_pilot_emails=entries)


@pytest.mark.parametrize("stored", ["\u017fponsor@example.test", "Different@example.test"])
def test_recovery_does_not_deliver_for_unsafe_historical_mailbox(client, lifecycle_engine, mailbox, stored):
    with Session(lifecycle_engine) as db, db.begin():
        db.add(User(email=stored, email_normalized="sponsor@example.test", password_hash=hash_password(PASSWORD),
                    email_verified_at=auth.utc_now()))
    response = post(client, "password-reset/request", {"email": "sponsor@example.test"})
    unknown = post(client, "password-reset/request", {"email": OTHER})
    assert response.status_code == unknown.status_code == 202
    assert response.json() == unknown.json() and mailbox.messages == []
    with Session(lifecycle_engine) as db:
        assert db.scalar(select(AccountActionToken.digest)) is None


def test_verification_request_and_recovery_do_not_reveal_account_status(client, lifecycle_engine, mailbox):
    seed_user(lifecycle_engine, verified=False)
    seed_user(lifecycle_engine, OTHER, verified=True, disabled=True)
    addresses = (EMAIL, OTHER, "absent@example.test")
    responses = [post(client, "verification/request", {"email": email}) for email in addresses]
    assert all(reply.status_code == 202 and reply.json() == responses[0].json() for reply in responses)
    assert [(email, purpose) for email, purpose, _ in mailbox.messages] == [(EMAIL, "verify_email")]
    denied = [post(client, "password-reset/request", {"email": email}) for email in addresses]
    assert all(reply.status_code == 202 and reply.json() == denied[0].json() for reply in denied)
    assert len(mailbox.messages) == 1
    assert login(client).status_code == login(client, email=OTHER).status_code == 401


def test_reset_requires_correct_purpose_and_account_and_revokes_every_session(client_at, lifecycle_engine, mailbox):
    seed_user(lifecycle_engine)
    seed_user(lifecycle_engine, OTHER, verified=False)
    with client_at() as first, client_at("192.0.2.2") as second:
        assert login(first).status_code == login(second).status_code == 200
        assert post(first, "verification/request", {"email": OTHER}).status_code == 202
        verification = mailbox.messages[-1][2]
        replies = [post(first, "password-reset/request", {"email": email}) for email in (EMAIL, "absent@example.test", EMAIL)]
        assert all(reply.status_code == 202 and reply.json() == replies[0].json() for reply in replies)
        older, latest = [token for address, purpose, token in mailbox.messages if (address, purpose) == (EMAIL, "reset_password")]
        assert older != latest
        with Session(lifecycle_engine) as db, db.begin():
            # Exercise purpose and account mismatches for an otherwise eligible account.
            db.scalar(select(User).where(User.email_normalized == OTHER)).email_verified_at = auth.utc_now()
        wrong_purpose = confirm(first, "password-reset/confirm", verification, email=OTHER)
        wrong_account = confirm(first, "password-reset/confirm", latest, email=OTHER)
        assert wrong_purpose.status_code == wrong_account.status_code == 400
        assert wrong_purpose.json() == wrong_account.json() == {"detail": "Invalid or expired account link."}

        # An unsolicited second request does not break a previously delivered link.
        assert confirm(first, "password-reset/confirm", older).status_code == 204
        for browser in (first, second):
            assert browser.get(f"{BASE}/me").status_code == 401
        for used in (older, latest):
            assert confirm(first, "password-reset/confirm", used).status_code == 400
        assert login(first).status_code == 401
        assert login(first, password=NEW_PASSWORD).status_code == 200
    with Session(lifecycle_engine) as db:
        assert db.scalar(select(func.count()).select_from(AuthSession).where(AuthSession.revoked_at.is_not(None))) == 2
        assert all(action.consumed_at is not None for action in db.scalars(
            select(AccountActionToken).where(AccountActionToken.purpose == "reset_password")
        ))


@pytest.mark.parametrize(("path", "verified", "ttl"), [
    ("verification", False, "auth_verification_ttl_seconds"), ("password-reset", True, "auth_reset_ttl_seconds"),
])
def test_tokens_expire_at_deadline_and_expiry_does_not_change_password(client, lifecycle_engine, mailbox, clock, path, verified, ttl):
    seed_user(lifecycle_engine, verified=verified)
    assert post(client, f"{path}/request", {"email": EMAIL}).status_code == 202
    token = mailbox.messages[0][2]
    clock.return_value += timedelta(seconds=getattr(settings, ttl))
    assert confirm(client, f"{path}/confirm", token).status_code == 400
    with Session(lifecycle_engine) as db:
        assert verify_password(PASSWORD, db.scalar(select(User.password_hash)))
        assert db.scalar(select(AccountActionToken)).consumed_at is None


def test_unverified_accounts_lose_access_even_with_an_existing_cookie(client, lifecycle_engine):
    seed_user(lifecycle_engine)
    assert login(client).status_code == 200
    assert client.cookies.get(SESSION_COOKIE_NAME)
    with Session(lifecycle_engine) as db, db.begin():
        db.scalar(select(User)).email_verified_at = None
    assert client.get(f"{BASE}/me").status_code == 401
    assert client.get("/api/v1/businesses").status_code == 401
    assert login(client).status_code == 401


def test_pre_session_checks_and_errors_never_echo_sensitive_fields(client, lifecycle_engine, mailbox, caplog):
    seed_user(lifecycle_engine)
    args = {"email": EMAIL}
    endpoint = "password-reset/request"
    for headers in ({}, {"Origin": ORIGIN}, {**HEADERS, "Origin": "https://other.example.test"},
                    [*HEADERS.items(), ("Origin", ORIGIN)]):
        assert post(client, endpoint, args, headers).status_code == 403
    assert client.post(f"{BASE}/{endpoint}", headers=HEADERS, data=args).status_code == 415
    mailbox.fail = True
    response = post(client, endpoint, args)
    assert response.status_code == 202 and len(mailbox.messages) == 1
    token = mailbox.messages[0][2]
    rejected = confirm(client, "password-reset/confirm", token, password="too short")
    assert rejected.status_code == 422 and rejected.json() == {"detail": "Invalid authentication request."}
    assert token not in response.text + rejected.text + caplog.text
    assert "too short" not in rejected.text + caplog.text and EMAIL not in caplog.text
    with Session(lifecycle_engine) as db:
        job = db.scalar(select(AccountMailJob))
        assert job.status == "ambiguous" and job.ambiguous_at is not None


@pytest.mark.parametrize(("path", "policy", "allowed_status"), [
    ("login", "auth_login_limit", 401), ("register", "auth_registration_limit", 202),
    ("verification/request", "auth_verification_limit", 202),
    ("verification/confirm", "auth_verification_limit", 400),
    ("password-reset/request", "auth_recovery_limit", 202),
    ("password-reset/confirm", "auth_recovery_limit", 400),
])
def test_rate_limits_use_independent_peer_and_normalized_account_buckets(client_at, monkeypatch, clock, path, policy, allowed_status):
    monkeypatch.setattr(settings, policy, AuthRateLimit(window_seconds=60, per_ip=1, per_account=1))
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [EMAIL])
    body = {"email": EMAIL}
    if path == "login":
        body["password"] = PASSWORD
    if path.endswith("confirm"):
        body.update(password=PASSWORD, token="a" * 43)
    headers = LOGIN_HEADERS if path == "login" else HEADERS
    with client_at() as left, client_at("192.0.2.99") as right:
        assert post(left, path, body, headers).status_code == allowed_status
        account = post(right, path, {**body, "email": f" {EMAIL.upper()} "}, headers)
        spoofed = post(left, path, {**body, "email": OTHER},
                       {**headers, "X-Forwarded-For": "192.0.2.100", "X-Real-IP": "192.0.2.101"})
        assert account.status_code == spoofed.status_code == 429
        assert account.json() == spoofed.json()
        assert account.headers["retry-after"] == spoofed.headers["retry-after"] == "60"
        clock.return_value += timedelta(seconds=60)
        assert post(left, path, body, headers).status_code == allowed_status


def test_limiter_failure_fails_closed_before_login_or_account_work(client, lifecycle_engine, mailbox, monkeypatch, caplog):
    seed_user(lifecycle_engine)
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [OTHER])

    def unavailable(*_):
        raise OperationalError("secret database detail", {}, RuntimeError(PASSWORD))

    monkeypatch.setattr(rate_limit, "_consume", unavailable)
    responses = [login(client), post(client, "register", {"email": OTHER}),
                 post(client, "password-reset/request", {"email": EMAIL}),
                 confirm(client, "verification/confirm", "a" * 43)]
    assert all(response.status_code == 503 and response.json() == {"detail": "Authentication unavailable."}
               and "set-cookie" not in response.headers for response in responses)
    assert PASSWORD not in caplog.text and "secret database detail" not in caplog.text
    assert mailbox.messages == []
    with Session(lifecycle_engine) as db:
        assert db.scalar(select(func.count()).select_from(User)) == 1
        assert db.scalar(select(AuthSession.id)) is None
        assert db.scalar(select(AccountActionToken.digest)) is None


def test_unconfigured_mail_fails_closed_for_known_unknown_and_registration(client, lifecycle_engine, mailbox, monkeypatch):
    seed_user(lifecycle_engine)
    monkeypatch.delitem(app.dependency_overrides, get_mail_keys)
    monkeypatch.setattr(settings, "auth_mail_keyring_file", None)
    monkeypatch.setattr(settings, "auth_registration_enabled", True)
    monkeypatch.setattr(settings, "auth_pilot_emails", [OTHER])
    for path, address in [("password-reset/request", EMAIL), ("password-reset/request", OTHER), ("register", OTHER)]:
        assert post(client, path, {"email": address}).status_code == 503
    assert mailbox.messages == []
    with Session(lifecycle_engine) as db:
        assert db.scalar(select(func.count()).select_from(User)) == 1
        assert db.scalar(select(AccountActionToken.digest)) is None


@pytest.fixture
def postgres_only(request):
    if not request.config.getoption("--postgres-integration"):
        pytest.skip("Requires PostgreSQL row locking or independent writers")


@pytest.mark.parametrize(("action", "verified"), [("verification", False), ("password-reset", True)])
def test_invalid_confirmation_returns_without_waiting_for_user_lock(
    postgres_only, client_at, lifecycle_engine, mailbox, action, verified,
):
    seed_user(lifecycle_engine, verified=verified)
    with client_at() as existing, client_at("192.0.2.2") as unknown, ThreadPoolExecutor(max_workers=2) as pool:
        if verified:
            assert login(existing).status_code == 200
        assert post(existing, f"{action}/request", {"email": EMAIL}).status_code == 202
        [(recipient, _, valid_token)] = mailbox.messages
        assert recipient == EMAIL

        def snapshot(db):
            return (
                db.execute(select(AccountActionToken.digest, AccountActionToken.consumed_at, AccountActionToken.expires_at)).all(),
                db.execute(select(AuthSession.id, AuthSession.revoked_at, AuthSession.idle_expires_at)).all(),
            )

        with Session(lifecycle_engine) as holder, holder.begin():
            assert holder.scalar(select(User.id).where(User.email_normalized == EMAIL).with_for_update()) is not None
            before = snapshot(holder)
            invalid = "a" * 43 if valid_token != "a" * 43 else "b" * 43
            pending = pool.submit(confirm, existing, f"{action}/confirm", invalid)
            absent = pool.submit(confirm, unknown, f"{action}/confirm", invalid, OTHER)
            unknown_result = absent.result(timeout=8)
            result = pending.result(timeout=8)
            assert result.status_code == unknown_result.status_code == 400
            assert result.json() == unknown_result.json() == {"detail": "Invalid or expired account link."}
            assert snapshot(holder) == before

        assert confirm(existing, f"{action}/confirm", valid_token).status_code == 204


def test_valid_reset_rechecks_expiry_after_user_lock_wait(
    postgres_only, client, lifecycle_engine, mailbox, clock, monkeypatch,
):
    seed_user(lifecycle_engine)
    assert login(client).status_code == 200
    assert post(client, "password-reset/request", {"email": EMAIL}).status_code == 202
    token = mailbox.messages[0][2]
    reached_user_lock = Event()
    original = accounts._lock_user

    def observe_user_lock(db, email, **kwargs):
        reached_user_lock.set()
        return original(db, email, **kwargs)

    monkeypatch.setattr(accounts, "_lock_user", observe_user_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(lifecycle_engine) as holder, holder.begin():
            assert holder.scalar(select(User.id).where(User.email_normalized == EMAIL).with_for_update()) is not None
            pending = pool.submit(confirm, client, "password-reset/confirm", token)
            assert reached_user_lock.wait(timeout=8)
            assert not pending.done()
            clock.return_value += timedelta(seconds=settings.auth_reset_ttl_seconds)
        response = pending.result(timeout=8)
    assert response.status_code == 400 and response.json() == {"detail": "Invalid or expired account link."}
    with Session(lifecycle_engine) as db:
        assert db.scalar(select(AccountActionToken)).consumed_at is None
        assert db.scalar(select(AuthSession)).revoked_at is None
        assert verify_password(PASSWORD, db.scalar(select(User.password_hash)))


def test_concurrent_reset_with_distinct_links_has_one_winner(postgres_only, client_at, lifecycle_engine, mailbox, monkeypatch):
    seed_user(lifecycle_engine)
    with client_at() as first, client_at("192.0.2.2") as second:
        assert post(first, "password-reset/request", {"email": EMAIL}).status_code == 202
        assert post(first, "password-reset/request", {"email": EMAIL}).status_code == 202
        tokens = [item[2] for item in mailbox.messages]
        barrier = Barrier(2)
        original = accounts._lock_user

        def lock_together(db, email, **kwargs):
            barrier.wait(timeout=8)
            return original(db, email, **kwargs)

        with monkeypatch.context() as race, ThreadPoolExecutor(max_workers=2) as pool:
            race.setattr(accounts, "_lock_user", lock_together)
            passwords = (NEW_PASSWORD, NEW_PASSWORD + " second")
            pending = [pool.submit(confirm, browser, "password-reset/confirm", token, EMAIL, password)
                       for browser, token, password in zip((first, second), tokens, passwords)]
            results = [job.result(timeout=12).status_code for job in pending]
        assert sorted(results) == [204, 400]
        assert login(first, password=passwords[results.index(204)]).status_code == 200


def test_reset_prevents_inflight_login_from_issuing_a_session(postgres_only, client_at, lifecycle_engine, mailbox, monkeypatch):
    seed_user(lifecycle_engine)
    with client_at() as first, client_at("192.0.2.2") as second:
        assert post(first, "password-reset/request", {"email": EMAIL}).status_code == 202
        verified, release = Event(), Event()
        original = auth.verify_password

        def verify_then_wait(*args):
            result = original(*args)
            verified.set()
            assert release.wait(8)
            return result

        with monkeypatch.context() as race, ThreadPoolExecutor(max_workers=1) as pool:
            race.setattr(auth, "verify_password", verify_then_wait)
            pending = pool.submit(login, second)
            try:
                assert verified.wait(8)
                assert confirm(first, "password-reset/confirm", mailbox.messages[-1][2]).status_code == 204
            finally:
                release.set()
            assert pending.result(timeout=8).status_code == 401
    with Session(lifecycle_engine) as db:
        assert db.scalar(select(AuthSession.id)) is None


def test_concurrent_requests_share_account_cap_across_connections(postgres_only, client_at, monkeypatch):
    monkeypatch.setattr(settings, "auth_login_limit", AuthRateLimit(per_ip=10, per_account=2))
    ready = Barrier(5)

    def attempt(index):
        with client_at(f"192.0.2.{index + 1}") as client:
            ready.wait(timeout=8)
            return login(client).status_code

    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sorted(pool.map(attempt, range(5), timeout=15)) == [401, 401, 429, 429, 429]


@pytest.mark.parametrize("bad", ["   " * 6, "z" * 20, "password12345678", EMAIL.upper(),
                                 "has a control\x07 character", "x" * 129])
def test_password_policy_rejects_weak_or_invalid_input(bad):
    with pytest.raises(ValidationError):
        AccountActionConfirmation(email=EMAIL, token="a" * 43, password=bad)


def test_email_validation_canonicalizes_without_provider_alias_rules():
    assert AccountEmailRequest(email="  User+Pilot@Example.Test ").email == "user+pilot@example.test"
    for bad in ("a..b@example.test", "a@-example.test", "a@example.test\nBCC: b@example.test"):
        with pytest.raises(ValidationError):
            AccountEmailRequest(email=bad)


def test_smtp_adapter_uses_trusted_https_fragment_and_tls_without_sending(monkeypatch):
    transport = Mock()
    transport.send_message.return_value = {}
    connect = Mock(return_value=transport)
    transport.__enter__ = Mock(return_value=transport)
    transport.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(account_mail.smtplib, "SMTP_SSL", connect)
    settings = AuthSMTP(host="mail.example.test", sender="pilot@example.test", username="pilot", password=SecretStr("fixture"))
    account_mail.SMTPAccountMailer(settings, ORIGIN).send(EMAIL, "reset_password", "a" * 43)
    message = transport.send_message.call_args.args[0]
    url = next(line for line in message.get_content().splitlines() if line.startswith("https://"))
    parsed = urlsplit(url)
    assert (parsed.netloc, parsed.path, parsed.query) == ("pilot.example.test", "/reset-password", "")
    assert parse_qs(parsed.fragment) == {"email": [EMAIL], "token": ["a" * 43]}
    assert connect.call_args.args == ("mail.example.test", 465)
    assert connect.call_args.kwargs["context"].check_hostname
