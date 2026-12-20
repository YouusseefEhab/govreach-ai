"""Authentication and durable consumption for the operator-only Stage 3E runner."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from time import time
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.creative_container_profile import REAL_CONTAINER_CANDIDATE

from .bundle import HERE, _json, _regular


SCOPE = "stage3e-disposable-synthetic-only"
CASES = ["one-reviewed-draft", "one-cancellation"]
MAX_SECONDS = 900
DOMAIN = b"marketpilot.stage3e.approval.v1\n"
# Install public trust anchors through a reviewed commit. Neither role has an
# anchor by default. Trust is never bootstrapped from the submitted record.
REVIEWERS: dict[str, str] = {}
OWNERS: dict[str, str] = {}
FIELDS = {"approval_id", "scope", "commit", "image", "profile_digest", "host_id", "daemon_id",
          "postgres_id", "system_id", "endpoint", "root", "root_id", "ledger_id", "expires_at", "cases",
          "wall_seconds", "independent_reviewer", "project_owner"}


def _external(path, *, directory=False):
    if (not path.is_absolute() or path != path.resolve(strict=True) or path.is_relative_to(HERE.parent)
            or not _regular(path, directory=directory)
            or any(not _regular(parent, directory=True) for parent in path.parents)):
        raise ValueError("Stage 3E requires ordinary external approval and isolation paths")
    return path


def _unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate Stage 3E approval field")
    return result


def isolation_id(root):
    info = _external(root, directory=True).stat()
    if not info.st_ino:
        raise ValueError("The Stage 3E isolation filesystem must expose a durable directory identity")
    return sha256(f"stage3e-root:{info.st_dev}:{info.st_ino}".encode("ascii")).hexdigest()


def _uuid(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def _verify_signature(key, signature, message):
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, message)
    except (InvalidSignature, ValueError):
        raise ValueError("Invalid Stage 3E signature") from None


def _reviewed_host_binding(machine, inventory):
    # A single NVIDIA device on the reviewed laptop. Never log its UUID.
    match = re.fullmatch(
        rb"0, GPU-([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}), "
        rb"NVIDIA GeForce RTX 3060 Laptop GPU, 6144, 610\.60\r?\n?", inventory,
    )
    if not match or not UUID(match[1].decode("ascii")).int:
        raise ValueError("Expected exactly the reviewed laptop GPU and driver")
    digest = sha256(b"marketpilot-stage3e-windows-gpu-v1\0" + machine.bytes + inventory.rstrip(b"\r\n")).hexdigest()
    return digest, UUID(match[1].decode("ascii"))


def _host_binding():
    if os.name != "nt":
        raise ValueError("Stage 3E hardware approval is limited to the Windows review host")
    import ctypes
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                       winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        value = UUID(winreg.QueryValueEx(key, "MachineGuid")[0])
    # Windows NVML needs ProgramFiles. Do not forward the caller's search path.
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion", 0,
                       winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        programs = winreg.QueryValueEx(key, "ProgramFilesDir")[0]
    directory = ctypes.create_unicode_buffer(32768)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise ValueError("Windows system directory is unavailable")
    system = Path(directory.value)
    try:
        inventory = subprocess.check_output(
            [str(system / "nvidia-smi.exe"), "--query-gpu=index,uuid,name,memory.total,driver_version",
             "--format=csv,noheader,nounits"],
            cwd=system, env={"SystemRoot": str(system.parent), "ProgramFiles": programs}, stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Cannot verify the reviewed GPU") from None
    return _reviewed_host_binding(value, inventory)


def machine_id():
    # Only the digest goes into describe and the two-party signed payload.
    return _host_binding()[0]


def committed_revision():
    def git(*arguments):
        return subprocess.check_output(["git", *arguments], cwd=HERE.parent, timeout=10).decode("utf-8")

    if git("diff", "HEAD", "--name-only").strip() or any(
        path and not path.startswith("local_ai/") for path in git("ls-files", "--others", "--exclude-standard", "-z").split("\0")
    ):
        raise ValueError("Stage 3E requires the exact clean reviewed checkout")
    return git("rev-parse", "HEAD").strip()


@dataclass(frozen=True, slots=True)
class Approval:
    path: Path
    fingerprint: str
    approval_id: str
    ledger_id: str
    root: Path
    root_id: str
    daemon_id: str
    postgres_id: str
    system_id: str
    endpoint: str
    expires: float
    wall_seconds: int
    cases: tuple[str, ...]
    gpu_uuid: UUID = field(repr=False)

    def assert_current(self):
        if time() >= self.expires or sha256(_json(_external(self.path), limit=8192)).hexdigest() != self.fingerprint:
            raise ValueError("Stage 3E approval expired or was edited")
        if isolation_id(self.root) != self.root_id:
            raise ValueError("The approved Stage 3E isolation directory changed")


def read_approval(path):
    raw, payload = _authenticate(path, FIELDS, DOMAIN, REVIEWERS, OWNERS)
    if payload["scope"] != SCOPE or payload["cases"] not in (CASES[:1], CASES):
        raise ValueError("Stage 3E approval scope does not match this run")
    return _binding(path, raw, payload)


def _authenticate(path, fields, domain, reviewers, owners):
    raw = _json(_external(path), limit=8192)
    envelope = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signatures"}:
        raise ValueError("Stage 3E requires an authenticated approval envelope")
    payload, signatures = envelope["payload"], envelope["signatures"]
    if (not isinstance(payload, dict) or set(payload) != fields or not isinstance(signatures, dict)
            or set(signatures) != {"independent_reviewer", "project_owner"}):
        raise ValueError("Invalid Stage 3E approval envelope")
    message = domain + json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    identities, keys = set(), set()
    for role, trust, decision in (("independent_reviewer", reviewers, "approved"), ("project_owner", owners, "accepted")):
        proof = signatures[role]
        if (not isinstance(proof, dict) or set(proof) != {"public_key", "signature"}
                or not isinstance(proof["public_key"], str) or not re.fullmatch(r"[a-f0-9]{64}", proof["public_key"])
                or not isinstance(proof["signature"], str) or not re.fullmatch(r"[a-f0-9]{128}", proof["signature"])):
            raise ValueError("Invalid Stage 3E signature encoding")
        key = bytes.fromhex(proof["public_key"])
        fingerprint = sha256(key).hexdigest()
        identity = trust.get(fingerprint)
        if (identity is None or fingerprint in keys or identity in identities
                or payload[role] != {"identity": identity, "decision": decision}):
            raise ValueError("Separate trusted reviewer and owner signatures are required")
        _verify_signature(key, bytes.fromhex(proof["signature"]), message)
        keys.add(fingerprint)
        identities.add(identity)
    return raw, payload


def _binding(path, raw, payload):
    candidate = REAL_CONTAINER_CANDIDATE
    # The Docker selector and the signed digest must come from the same observation.
    host_id, gpu_uuid = _host_binding()
    if (payload["image"] != candidate.image
            or payload["profile_digest"] != candidate.digest or payload["commit"] != committed_revision()
            or payload["host_id"] != host_id or not _uuid(payload["approval_id"]) or not _uuid(payload["ledger_id"])
            or type(payload["wall_seconds"]) is not int or not 60 < payload["wall_seconds"] <= MAX_SECONDS
            or not isinstance(payload["expires_at"], str)
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", payload["expires_at"])
            or not isinstance(payload["postgres_id"], str) or not re.fullmatch(r"[a-f0-9]{64}", payload["postgres_id"])
            or not isinstance(payload["system_id"], str) or not re.fullmatch(r"[1-9][0-9]{0,19}", payload["system_id"])
            or not isinstance(payload["endpoint"], str) or not re.fullmatch(r"127\.0\.0\.1:[0-9]{4,5}", payload["endpoint"])
            or not isinstance(payload["daemon_id"], str) or not 1 <= len(payload["daemon_id"]) <= 128
            or not payload["daemon_id"].isprintable() or not isinstance(payload["root"], str)):
        raise ValueError("Stage 3E approval scope does not match this run")
    expires = datetime.fromisoformat(payload["expires_at"]).astimezone(timezone.utc).timestamp()
    root = _external(Path(payload["root"]), directory=True)
    if root.name != "marketpilot-stage3e-run-" + payload["approval_id"]:
        raise ValueError("Stage 3E requires a unique approved isolation root")
    result = Approval(path, sha256(raw).hexdigest(), payload["approval_id"], payload["ledger_id"], root, payload["root_id"],
                      payload["daemon_id"], payload["postgres_id"], payload["system_id"], payload["endpoint"],
                      expires, payload["wall_seconds"], tuple(payload["cases"]), gpu_uuid)
    result.assert_current()
    return result


def ledger_path():
    return Path.home() / ".marketpilot-stage3e-authorization" / "runs.sqlite3"


def initialize_ledger():
    path = ledger_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _external(path.parent, directory=True)
    with path.open("xb"):
        pass
    ident = uuid4().hex
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA synchronous=EXTRA")
        db.execute("CREATE TABLE ledger (id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO ledger VALUES (?)", (ident,))
        db.execute("CREATE TABLE claims (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, token TEXT NOT NULL, "
                   "pid INTEGER NOT NULL, deadline REAL NOT NULL, child INTEGER)")
    return ident


def _ledger(approval):
    path = _external(ledger_path())
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3)
    try:
        db.execute("PRAGMA synchronous=EXTRA")
        if db.execute("SELECT id FROM ledger").fetchall() != [(approval.ledger_id,)]:
            raise ValueError("The Stage 3E replay ledger does not match the signed approval")
        return db
    except Exception:
        db.close()
        raise


def consume(approval, token, deadline):
    approval.assert_current()
    db = _ledger(approval)
    try:
        with db:
            db.execute("INSERT INTO claims (id, fingerprint, token, pid, deadline) VALUES (?, ?, ?, ?, ?)", (
                approval.approval_id, approval.fingerprint, sha256(token.encode("ascii")).hexdigest(),
                os.getpid(), deadline,
            ))
    except sqlite3.IntegrityError:
        raise ValueError("The Stage 3E approval has already been consumed") from None
    finally:
        db.close()


def assert_unused(approval):
    approval.assert_current()
    db = _ledger(approval)
    try:
        if db.execute("SELECT 1 FROM claims WHERE id=?", (approval.approval_id,)).fetchone() is not None:
            raise ValueError("The Stage 3E approval has already been consumed")
    finally:
        db.close()


def launched_deadline(approval):
    token = os.environ.get("MARKETPILOT_STAGE3E_WATCHDOG_TOKEN", "")
    if not re.fullmatch(r"[a-f0-9]{64}", token):
        raise ValueError("Stage 3E requires the bounded approval launcher")
    db = _ledger(approval)
    try:
        expected = (approval.fingerprint, sha256(token.encode("ascii")).hexdigest(), os.getppid())
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT fingerprint, token, pid, deadline, child FROM claims WHERE id=?",
                             (approval.approval_id,)).fetchone()
            if row is None or row[:3] != expected or not time() < row[3] <= approval.expires or row[4] not in (None, os.getpid()):
                raise ValueError("Stage 3E watchdog or replay claim does not match")
            if row[4] is None:
                db.execute("UPDATE claims SET child=? WHERE id=?", (os.getpid(), approval.approval_id))
            return row[3]
    finally:
        db.close()
