from hashlib import sha256
from ipaddress import IPv6Address, ip_address

from sqlalchemy import case
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core.config import AuthRateLimit
from app.core.security import normalize_email
from app.models import AuthRateLimitBucket as Bucket
from app.services import auth, security_audit


class RateLimitUnavailable(Exception):
    pass


class RateLimitExceeded(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


def _client_ip(peer: str | None) -> str:
    # Use the ASGI peer only. Forwarding headers must be sanitized by a trusted ingress.
    try:
        address = ip_address(peer)
    except ValueError:
        raise RateLimitUnavailable from None
    if isinstance(address, IPv6Address):
        if address.scope_id is not None:
            raise RateLimitUnavailable
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
    return str(address)


def _consume(db: Session, key: bytes, now: int, window: int, limit: int) -> int:
    insert = {"postgresql": pg_insert, "sqlite": sqlite_insert}.get(db.get_bind().dialect.name)
    if insert is None:
        raise RateLimitUnavailable
    expired = Bucket.expires_at <= now
    # The unique-key upsert serializes competing requests from independent workers.
    attempts, expires = db.execute(
        insert(Bucket).values(key_digest=key, attempts=1, expires_at=now + window)
        .on_conflict_do_update(index_elements=[Bucket.key_digest], set_={
            "attempts": case((expired, 1), (Bucket.attempts <= limit, Bucket.attempts + 1), else_=Bucket.attempts),
            "expires_at": case((expired, now + window), else_=Bucket.expires_at),
        }).returning(Bucket.attempts, Bucket.expires_at)
    ).one()
    return max(1, expires - now) if attempts > limit else 0


def enforce(db: Session, operation: str, peer: str | None, email: str, policy: AuthRateLimit) -> None:
    address = _client_ip(peer)
    account = normalize_email(email)
    now = int(auth.utc_now().timestamp())
    ip_key = sha256(f"{operation}:ip:{address}".encode()).digest()
    retry_after = _consume(db, ip_key, now, policy.window_seconds, policy.per_ip)
    if not retry_after:
        account_key = sha256(f"{operation}:account:{account}".encode()).digest()
        retry_after = _consume(db, account_key, now, policy.window_seconds, policy.per_account)
    # Account work starts only after counters commit. Failed credentials still consume attempts.
    db.commit()
    if retry_after:
        security_audit.record_denial(db, "auth_rate_limit")
        raise RateLimitExceeded(retry_after)
