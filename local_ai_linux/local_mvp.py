"""Private synthetic browser demonstration only. No default or backend authority."""

from datetime import datetime
from hashlib import sha256
import json
import re
from time import time

from . import browser_approval as browser, stage3e_approval as base
from .bundle import HERE, _json


# Provision only the confirmed SHA-256 of the owner's raw Ed25519 public key
# in a separate reviewed commit. Never learn it from the grant or environment.
OWNER_SHA256 = "a3fe45adff0191664428a167139f7cb632f235f9e396f5949bf07eed47beaf12"
DOMAIN = b"marketpilot.browser.local-mvp.v1\n"
SCOPE = "local-mvp-disposable-https-v1"
FIELDS = (browser.FIELDS - {"independent_reviewer"}) | {"issued_at", "risk_acceptance", "risk_review_sha256"}
RISKS = ("perl_file_path", "sqlite_and_cpython", "native_and_driver", "host_gpu_attestation",
         "static_ui_only", "single_signer")


def risk_digest():
    # Git checkouts on Windows may use CRLF. Review the same UTF-8 text.
    return sha256((HERE / "LOCAL-MVP.md").read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _utc(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError("Invalid local MVP timestamp")
    return datetime.fromisoformat(value).timestamp()


def _message(data):
    if not re.fullmatch(r"[a-f0-9]{64}", OWNER_SHA256) or OWNER_SHA256 == "0" * 64:
        raise ValueError("Local MVP owner is not provisioned")
    if not isinstance(data, dict):
        raise ValueError("Invalid owner payload")
    photo_case = data.get("cases") == [browser.CASE, browser.PHOTO_CASE]
    if (set(data) != (FIELDS | {"photo"} if photo_case else FIELDS) or data["scope"] != SCOPE
            or data["cases"] not in ([browser.CASE, browser.VIDEO_CASE], [browser.CASE, browser.PHOTO_CASE])
            or data["project_owner"] != {"identity": OWNER_SHA256, "decision": "accepted"}
            or data["origin"] != browser.ORIGIN or type(data["max_attempts"]) is not int
            or data["max_attempts"] != 1):
        raise ValueError("Invalid local MVP owner or scope")
    if photo_case:
        from app.providers.text import GenerationError
        from app.services.provider_input import validate_provider_inputs

        photo = data["photo"]
        if not isinstance(photo, dict) or set(photo) != {"offer", "direction"}:
            raise ValueError("Explicit reviewed photographic direction required")
        browser.Product(**photo)
        try:
            validate_provider_inputs(photo)
        except GenerationError:
            raise ValueError("Invalid photographic direction") from None
    if (data["risk_review_sha256"] != risk_digest()
            or data["risk_acceptance"] != {risk: "accept-one-attempt" for risk in RISKS}):
        raise ValueError("Explicit local MVP residual risk decisions required")
    issued, expires = _utc(data["issued_at"]), _utc(data["expires_at"])
    if not issued <= time() < expires <= issued + 3600:
        raise ValueError("Local MVP grant must be current and valid for at most one hour")
    profile = base.REAL_CONTAINER_CANDIDATE
    if (data["commit"] != base.committed_revision() or data["image"] != profile.image
            or type(data["wall_seconds"]) is not int or not 60 < data["wall_seconds"] <= base.MAX_SECONDS):
        raise ValueError("Unexpected local MVP build or budget")
    profile.verify_gpu_candidate(
        approved_digest=data["profile_digest"],
        verified_manifest=(HERE / "model_manifest.json").read_bytes(),
        verified_wheel_lock=(HERE / "linux-amd64-cu126.lock.json").read_bytes(),
    )
    return DOMAIN + json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def signing_bytes(path):
    data = json.loads(_json(base._external(path), 7000), object_pairs_hook=base._unique_object)
    return _message(data)


def read_local_mvp(path):
    raw = _json(base._external(path), 8192)
    envelope = json.loads(raw, object_pairs_hook=base._unique_object)
    if (not isinstance(envelope, dict) or set(envelope) != {"payload", "signatures"}
            or not isinstance(envelope["signatures"], dict) or set(envelope["signatures"]) != {"project_owner"}):
        raise ValueError("Invalid local MVP envelope")
    proof = envelope["signatures"]["project_owner"]
    if (not isinstance(proof, dict) or set(proof) != {"public_key", "signature"}
            or not isinstance(proof["public_key"], str) or not re.fullmatch(r"[a-f0-9]{64}", proof["public_key"])
            or not isinstance(proof["signature"], str) or not re.fullmatch(r"[a-f0-9]{128}", proof["signature"])):
        raise ValueError("Invalid owner proof")
    data = envelope["payload"]
    message = _message(data)
    key = bytes.fromhex(proof["public_key"])
    if sha256(key).hexdigest() != OWNER_SHA256:
        raise ValueError("Untrusted local MVP owner")
    base._verify_signature(key, bytes.fromhex(proof["signature"]), message)
    return browser._bound_browser(path, raw, data, SCOPE)
