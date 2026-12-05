from base64 import urlsafe_b64decode
from dataclasses import dataclass, field
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_bytes
import stat
import sys
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.security import validate_mailbox


PILOT_KEYRING = Path("/run/secrets/mail_keyring")


class MailUnavailable(Exception):
    pass


class UnknownMailKey(Exception):
    pass


class InvalidEnvelope(Exception):
    pass


@dataclass(frozen=True)
class MailKeys:
    active: str
    keys: dict[str, bytes] = field(repr=False)

    def seal(self, job_id: UUID, purpose: str, digest: bytes, recipient: str, token: str) -> bytes:
        nonce = token_bytes(12)
        payload = json.dumps([recipient, token]).encode("ascii")
        return nonce + AESGCM(self.keys[self.active]).encrypt(
            nonce, payload, _aad(job_id, purpose, digest, self.active),
        )

    def open(self, job_id: UUID, purpose: str, digest: bytes, version: str, ciphertext: bytes) -> tuple[str, str]:
        key = self.keys.get(version)
        if key is None:
            raise UnknownMailKey
        try:
            recipient, token = json.loads(AESGCM(key).decrypt(
                ciphertext[:12], ciphertext[12:], _aad(job_id, purpose, digest, version),
            ))
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token) or sha256(token.encode("ascii")).digest() != digest:
                raise ValueError
            return validate_mailbox(recipient), token
        except (InvalidTag, ValueError, TypeError, UnicodeError):
            raise InvalidEnvelope from None


def _aad(job_id: UUID, purpose: str, digest: bytes, version: str) -> bytes:
    return f"marketpilot-account-mail-v1:{job_id}:{purpose}:{digest.hex()}:{version}".encode("ascii")


def _unique_object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _validate_pilot_file(metadata, read_only: bool, uid: int, groups: set[int]) -> None:
    mode = stat.S_IMODE(metadata.st_mode)
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid not in {0, uid}
            or mode not in {0o400, 0o440, 0o600, 0o640}
            or (mode & 0o040 and metadata.st_gid not in groups)
            or not read_only):
        raise ValueError


def _read_pilot_keyring(path: Path) -> str:
    if sys.platform != "linux" or path != PILOT_KEYRING or path.resolve(strict=True) != PILOT_KEYRING:
        raise ValueError
    with Path("/proc/self/mountinfo").open(encoding="utf-8", errors="replace") as mounts:
        if not any(line.split()[4] in {str(PILOT_KEYRING), str(PILOT_KEYRING.parent)} for line in mounts):
            raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, encoding="ascii") as file:
        _validate_pilot_file(os.fstat(fd), bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY),
                             os.geteuid(), {os.getegid(), *os.getgroups()})
        try:
            os.getxattr(fd, "system.posix_acl_access")
        except OSError as error:
            if error.errno not in (errno.ENODATA, errno.ENOTSUP):
                raise
        else:
            raise ValueError
        return file.read(8193)


def load_mail_keys(path: Path | None, *, pilot: bool = False) -> MailKeys:
    try:
        if path is None:
            raise ValueError
        if pilot:
            raw = _read_pilot_keyring(path)
        else:
            with path.open(encoding="ascii") as file:
                raw = file.read(8193)
        if len(raw) > 8192:
            raise ValueError
        data = json.loads(raw, object_pairs_hook=_unique_object)
        if set(data) != {"active", "keys"} or not isinstance(data["keys"], dict):
            raise ValueError
        versions = data["keys"]
        if not 1 <= len(versions) <= 8 or data["active"] not in versions:
            raise ValueError
        keys = {}
        for name, encoded in versions.items():
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", name) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", encoded):
                raise ValueError
            key = urlsafe_b64decode(encoded + "=")
            if len(set(key)) < 8 or key in keys.values():
                raise ValueError
            keys[name] = key
        return MailKeys(data["active"], keys)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        raise MailUnavailable from None
