import re
from secrets import token_urlsafe

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError


_password_hasher = PasswordHasher(type=Type.ID, memory_cost=19456, time_cost=2, parallelism=1)
_LOCAL_PART = re.compile(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*")
_DOMAIN_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


_dummy_hash = hash_password(token_urlsafe(32))


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def validate_mailbox(address: str) -> str:
    local, _, domain = address.partition("@")
    labels = domain.split(".")
    if (
        len(address) > 254 or not address.isascii() or len(local) > 64 or not _LOCAL_PART.fullmatch(local)
        or len(labels) < 2 or not all(_DOMAIN_LABEL.fullmatch(label) for label in labels)
    ):
        raise ValueError("Enter a valid email address")
    return address


def verify_password(password: str, password_hash: str | None) -> bool:
    if password_hash is None or not password_hash.startswith("$argon2id$"):
        password_hash = None
    try:
        verified = _password_hasher.verify(password_hash or _dummy_hash, password)
    except (InvalidHashError, VerificationError, UnicodeError):
        return False
    return verified and password_hash is not None


def password_needs_rehash(password_hash: str) -> bool:
    return _password_hasher.check_needs_rehash(password_hash)
