from datetime import timedelta
from hashlib import sha256
import re
from secrets import token_urlsafe
from uuid import UUID, uuid4

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.mail_crypto import MailKeys, MailUnavailable
from app.core.security import hash_password, normalize_email, validate_mailbox
from app.models import AccountActionToken, AccountMailJob, AuthSession, User
from app.services import auth, security_audit
from app.services.account_mail import AccountPurpose


_TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")


class InvalidAccountToken(Exception):
    pass


def _lock_user(db: Session, email: str, *, user_id: UUID | None = None) -> User | None:
    statement = select(User).where(User.email_normalized == email)
    if user_id is not None:
        statement = statement.where(User.id == user_id)
    return db.scalar(statement.with_for_update().execution_options(populate_existing=True))


def _eligible(user: User | None, purpose: AccountPurpose) -> bool:
    if user is None or user.disabled_at is not None:
        return False
    return (user.email_verified_at is None) == (purpose == "verify_email")


def _recipient(db: Session, email: str, purpose: AccountPurpose, *, registration: bool) -> tuple[User, str] | None:
    if registration:
        if not settings.auth_registration_enabled:
            return None
        approved = next((address for address in settings.auth_pilot_emails if normalize_email(address) == email), None)
        if approved is None or db.scalar(select(User.id).where(User.email_normalized == email)) is not None:
            return None
        # Concurrent enrollment must return the same generic response as an existing identity.
        insert = {"postgresql": pg_insert, "sqlite": sqlite_insert}.get(db.get_bind().dialect.name)
        if insert is None:
            raise MailUnavailable
        user = db.scalar(insert(User).values(email=approved, email_normalized=email, password_hash="!unusable")
                         .on_conflict_do_nothing(index_elements=[User.email_normalized]).returning(User))
    else:
        verified = User.email_verified_at.is_not(None) if purpose == "reset_password" else User.email_verified_at.is_(None)
        user_id = db.scalar(select(User.id).where(
            User.email_normalized == email, User.disabled_at.is_(None), verified,
        ))
        # A missing or ineligible identity need not wait on an account row lock.
        user = _lock_user(db, email, user_id=user_id) if user_id is not None else None
    if user is None or not _eligible(user, purpose):
        return None
    try:
        recipient = validate_mailbox(user.email)
    except ValueError:
        return None
    if normalize_email(recipient) != user.email_normalized:
        return None
    return user, recipient


def enqueue_action(db: Session, keys: MailKeys, email: str, purpose: AccountPurpose, *, registration=False) -> None:
    if db.get_bind().dialect.name == "postgresql":
        # Bound waits on account and queue rows. The auth route returns 503 on rollback.
        db.execute(text("SET LOCAL lock_timeout = '300ms'"))
        db.execute(text("SET LOCAL statement_timeout = '1500ms'"))
    target = _recipient(db, email, purpose, registration=registration)
    now = auth.utc_now()
    ttl = settings.auth_verification_ttl_seconds if purpose == "verify_email" else settings.auth_reset_ttl_seconds
    job = AccountMailJob(
        id=uuid4(), purpose=purpose, status="suppressed", attempts=0, next_attempt_at=now,
        expires_at=now + timedelta(seconds=ttl), created_at=now, updated_at=now,
    )
    try:
        token = token_urlsafe(32)
        digest = sha256(token.encode("ascii")).digest()
        # Exercise the same crypto path for suppressed requests. Their envelope stays in memory.
        envelope = keys.seal(job.id, purpose, digest, target[1] if target is not None else email, token)
    except Exception:
        raise MailUnavailable from None
    if target is not None:
        user, _ = target
        db.add(AccountActionToken(digest=digest, user_id=user.id, purpose=purpose, created_at=now, expires_at=job.expires_at))
        db.flush()
        job.status = "queued"
        job.key_version = keys.active
        job.token_digest = digest
        job.ciphertext = envelope
    # Suppressed requests also exercise durable queue writes and store no recipient or token.
    db.add(job)
    action = "recovery_requested" if purpose == "reset_password" else "verification_requested"
    security_audit.append(db, action)
    db.commit()


def confirm_action(db: Session, email: str, token: str, password: str, purpose: AccountPurpose) -> None:
    if not _TOKEN_FORMAT.fullmatch(token):
        raise InvalidAccountToken
    digest = sha256(token.encode("ascii")).digest()
    # Screen the submitted link without taking any account locks.
    user_id = db.scalar(
        select(AccountActionToken.user_id).join(User, User.id == AccountActionToken.user_id).where(
            AccountActionToken.digest == digest,
            AccountActionToken.purpose == purpose,
            AccountActionToken.consumed_at.is_(None),
            AccountActionToken.expires_at > auth.utc_now(),
            User.email_normalized == email,
        )
    )
    if user_id is None:
        raise InvalidAccountToken
    # Match login and tenant writers' lock order: user before token and session rows.
    user = _lock_user(db, email, user_id=user_id)
    if not _eligible(user, purpose):
        raise InvalidAccountToken
    scope = (
        AccountActionToken.user_id == user.id,
        AccountActionToken.purpose == purpose,
        AccountActionToken.consumed_at.is_(None),
    )
    available = db.scalar(select(AccountActionToken.expires_at).where(*scope, AccountActionToken.digest == digest)
                          .with_for_update())
    if available is None or auth.as_utc(available) <= auth.utc_now():
        raise InvalidAccountToken
    password_hash = hash_password(password)
    now = auth.utc_now()
    consumed = db.scalar(update(AccountActionToken).where(
        *scope, AccountActionToken.digest == digest, AccountActionToken.expires_at > now,
    ).values(consumed_at=now).returning(AccountActionToken.digest))
    if consumed is None:
        raise InvalidAccountToken
    user.password_hash = password_hash
    if purpose == "verify_email":
        user.email_verified_at = now
    db.execute(update(AccountActionToken).where(*scope).values(consumed_at=now))
    db.execute(update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
               .values(revoked_at=now))
    digests = select(AccountActionToken.digest).where(
        AccountActionToken.user_id == user.id, AccountActionToken.purpose == purpose,
    )
    db.execute(update(AccountMailJob).where(
        AccountMailJob.token_digest.in_(digests), AccountMailJob.status.in_(("queued", "sending")),
    ).values(status="cancelled", claim_id=None, lease_expires_at=None, ciphertext=None, key_version=None, updated_at=now))
    # An authorized dispatch may already have reached SMTP. Preserve its fence and audit outcome.
    action = "verification_confirmed" if purpose == "verify_email" else "recovery_confirmed"
    security_audit.append(db, action, actor=user.id)
    if purpose == "reset_password":
        security_audit.append(db, "sessions_revoked", actor=user.id)
    db.commit()
