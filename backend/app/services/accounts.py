from datetime import timedelta
from hashlib import sha256
import logging
import re
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password, normalize_email, validate_mailbox
from app.models import AccountActionToken, AuthSession, User
from app.services import auth
from app.services.account_mail import AccountMailer, AccountPurpose


_TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")
_log = logging.getLogger(__name__)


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


def _issue_token(db: Session, email: str, purpose: AccountPurpose, *, registration: bool) -> tuple[str, str] | None:
    if registration:
        if not settings.auth_registration_enabled:
            return None
        approved = next((address for address in settings.auth_pilot_emails if normalize_email(address) == email), None)
        if approved is None or _lock_user(db, email) is not None:
            return None
        # Mailbox possession is required to choose the first usable password.
        user = User(email=approved, email_normalized=email, password_hash="!unusable")
        db.add(user)
        db.flush()
    else:
        user = _lock_user(db, email)
    if user is None or not _eligible(user, purpose):
        return None
    try:
        recipient = validate_mailbox(user.email)
    except ValueError:
        return None
    if normalize_email(recipient) != user.email_normalized:
        return None
    token = token_urlsafe(32)
    now = auth.utc_now()
    ttl = settings.auth_verification_ttl_seconds if purpose == "verify_email" else settings.auth_reset_ttl_seconds
    db.add(AccountActionToken(
        digest=sha256(token.encode("ascii")).digest(), user_id=user.id, purpose=purpose,
        created_at=now, expires_at=now + timedelta(seconds=ttl),
    ))
    return recipient, token


def prepare_and_send(bind, mailer: AccountMailer, email: str, purpose: AccountPurpose, *, registration=False) -> None:
    # Perform lookup and delivery after the generic acceptance response. The token exists only in memory.
    try:
        with Session(bind) as db, db.begin():
            delivery = _issue_token(db, email, purpose, registration=registration)
    except SQLAlchemyError:
        _log.warning("Account message preparation failed")
        return
    if delivery is not None:
        recipient, token = delivery
        try:
            mailer.send(recipient, purpose, token)
        except Exception:
            # Mail transports may include the recipient, token, or credentials in exception details.
            _log.warning("Account message delivery failed")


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
    db.commit()
