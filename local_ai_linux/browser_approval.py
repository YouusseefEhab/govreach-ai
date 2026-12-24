"""Independent, one-shot browser grant. Never imported by the deployed application."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from time import time
from uuid import UUID

from app.product_photos import FIRST_PHOTO, Product
from . import stage3e_approval as base
from .bundle import _json, _regular


DOMAIN = b"marketpilot.browser.gpu.v1\n"
SCOPE = "stage4b-disposable-https-owner-only"
CASE = "one-english-square-draft"
VIDEO_CASE = "one-approved-source-square-video-10s-en-or-ar-EG"
PHOTO_CASE = "one-signed-photo-optional-approved-cpu-branding-v1"
REVIEWERS: dict[str, str] = {}
OWNERS: dict[str, str] = {}
FIELDS = base.FIELDS | {"media_root", "media_id", "business_id", "campaign_id", "operator_id",
                        "origin", "ui_sha256", "certificate_sha256", "max_attempts", "plan_id", "request_nonce"}
ORIGIN = "https://127.0.0.1:18443"


def frontend_files(root):
    """Load only the reviewed application bytes. No live filesystem serving."""
    directory = base._external(root / "ui", directory=True)
    files = {}
    remaining = 16 * 1024**2
    digest = sha256()
    for path in sorted(directory.rglob("*"), key=lambda p: p.as_posix()):
        if _regular(path, directory=True):
            continue
        name = path.relative_to(directory).as_posix()
        if len(files) >= 128 or path.suffix not in {".css", ".js", ".html", ".svg", ".png", ".ico", ".woff2"}:
            raise ValueError("Unexpected browser build entry")
        body = _json(base._external(path), remaining)
        remaining -= len(body)
        files[name] = body
        digest.update(name.encode("ascii") + b"\0" + sha256(body).digest())
    if "index.html" not in files:
        raise ValueError("Missing reviewed frontend")
    return digest.hexdigest(), files


def bindings(root):
    media = root / "media"
    return dict(media_root=str(media), media_id=base.isolation_id(media),
                ui_sha256=frontend_files(root)[0],
                certificate_sha256=sha256(_json(base._external(root / "https.pem"), 16384)).hexdigest())


@dataclass(frozen=True)
class BrowserGrant:
    approval: base.Approval
    media: Path
    media_id: str
    business: UUID
    campaign: int
    operator: UUID
    ui_sha256: str
    plan: UUID
    request_nonce: UUID
    photo: Product = FIRST_PHOTO

    @property
    def includes_video(self):
        return self.approval.cases == (CASE, VIDEO_CASE)

    @property
    def includes_branding(self):
        return self.approval.cases == (CASE, PHOTO_CASE)

    def check(self):
        self.approval.assert_current()
        if base.isolation_id(self.media) != self.media_id:
            raise ValueError("Approved media directory changed")

    def claim_dispatch(self, *, business, campaign, actor, plan, job, fence, nonce, attempt):
        """Second irreversible CAS, after the watchdog claim and before Docker create."""
        if ((business, campaign, actor) != (self.business, self.campaign, self.operator)
                or plan != self.plan or not all(isinstance(v, UUID) for v in (job, nonce, fence))
                or type(attempt) is not int or attempt != 1):
            raise ValueError("Outside approved browser attempt")
        self.check()
        deadline = base.launched_deadline(self.approval)
        db = base._ledger(self.approval)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                self.check()
                if time() >= deadline:
                    raise ValueError("Expired browser attempt")
                db.execute("CREATE TABLE IF NOT EXISTS browser_dispatches (approval TEXT PRIMARY KEY "
                           "REFERENCES claims(id), request TEXT UNIQUE NOT NULL, job TEXT UNIQUE NOT NULL, "
                           "fence TEXT NOT NULL, nonce TEXT UNIQUE NOT NULL)")
                db.execute("INSERT INTO browser_dispatches VALUES (?,?,?,?,?)",
                           (self.approval.approval_id, self.request_nonce.hex, job.hex, fence.hex, nonce.hex))
        except sqlite3.IntegrityError:
            raise ValueError("Browser dispatch already consumed") from None
        finally:
            db.close()


def read_browser(path):
    raw, data = base._authenticate(path, FIELDS, DOMAIN, REVIEWERS, OWNERS)
    return _bound_browser(path, raw, data, SCOPE)


def _bound_browser(path, raw, data, scope):
    """Shared resource checks after the selected policy authenticated the envelope."""
    ids = [data[k] for k in ("business_id", "operator_id", "plan_id", "request_nonce", "approval_id")]
    allowed = ([CASE], [CASE, VIDEO_CASE]) if scope == SCOPE else ([CASE, PHOTO_CASE], [CASE, VIDEO_CASE])
    if (data["scope"] != scope or data["cases"] not in allowed or data["origin"] != ORIGIN
            or type(data["max_attempts"]) is not int or data["max_attempts"] != 1
            or type(data["campaign_id"]) is not int or not 0 < data["campaign_id"] < 2**31
            or not all(base._uuid(i) for i in ids) or len(set(ids)) != len(ids) or "0"*32 in ids):
        raise ValueError("Invalid browser approval scope")
    approval = base._binding(path, raw, data)
    if any(data[k] != v for k, v in bindings(approval.root).items()):
        raise ValueError("Browser assets or media identity changed")
    grant = BrowserGrant(approval, approval.root / "media", data["media_id"], UUID(data["business_id"]),
                         data["campaign_id"], UUID(data["operator_id"]), data["ui_sha256"],
                         UUID(data["plan_id"]), UUID(data["request_nonce"]),
                         Product(**data["photo"]) if "photo" in data else FIRST_PHOTO)
    grant.check()
    return grant


def signing_bytes(path):
    data = json.loads(_json(base._external(path), 7000), object_pairs_hook=base._unique_object)
    if not isinstance(data, dict) or set(data) != FIELDS or data["scope"] != SCOPE:
        raise ValueError("Invalid browser payload")
    return DOMAIN + json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
