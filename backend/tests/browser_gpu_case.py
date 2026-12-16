"""Operator-only, single signed browser case. Never part of normal pytest discovery."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import re
from threading import Event, Lock
from time import monotonic, time

from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.core.config import settings
from app.core.database import get_db
from app.creative_container_profile import REAL_CONTAINER_CANDIDATE
from app.creative_storage import LocalAssetStore
from app.main import app
from app.models import Business, Campaign, Membership, User
from app.models.creative import container_attempts, jobs, plans, reservations, variants
from app.services import creative
from browser_e2e import FrontendFiles, serve_loopback
from local_ai_linux import stage3e_approval as base
from local_ai_linux.browser_approval import ORIGIN, frontend_files, read_browser
from local_ai_linux.browser_run import target
from local_ai_linux.gpu_worker_adapter import GpuTestContainerAdapter, _match_preflight, _verified_stage
from postgres_integration import isolated_postgres_schema, postgres_test_url


def seed(engine, grant, password_hash):
    email = "owner@browser.example.test"
    with Session(engine) as db, db.begin():
        user = User(id=grant.operator, email=email, email_normalized=email, password_hash=password_hash,
                    email_verified_at=datetime.now(timezone.utc))
        business = Business(id=grant.business, display_name="Synthetic Bakery")
        db.add(Membership(user=user, business=business, role="owner"))
        db.flush()
        db.add(Campaign(id=grant.campaign, business_id=grant.business, campaign_type="marketing", domain="marketing",
                        title="Synthetic pastry box", business_name=business.display_name, language="english",
                        offer_summary="Pastry box for pickup", objective="Show the pastry box",
                        target_audience="Synthetic visitors", status="draft", channels=[]))
        db.flush()
        plan = grant.plan
        db.execute(plans.insert().values(
            id=plan, revision=1, author_id=grant.operator, business_id=grant.business, campaign_id=grant.campaign,
            snapshot={"version": 2, "theme": "blue", "locale": "english", "business_name": business.display_name,
                      "offer": "Pastry box for pickup", "objective": "Show the pastry box",
                      "audience": "Synthetic visitors", "brief": ""}, created_at=datetime.now(timezone.utc),
        ))
        return plan


def private_app(grant, files):
    # No path lookups into the isolation root. Only the signed UI is served.
    campaign = f"/api/v1/campaigns/{grant.campaign}"
    mime = {".css": "text/css", ".js": "text/javascript", ".html": "text/html", ".svg": "image/svg+xml",
            ".ico": "image/x-icon", ".woff2": "font/woff2", ".png": "image/png"}

    async def handle(scope, receive, send):
        if scope["type"] == "lifespan":
            return await app(scope, receive, send)
        if scope["type"] != "http":
            return
        grant.check()
        method, path = scope["method"], scope["path"]
        hosts = [v for k, v in scope["headers"] if k == b"host"]
        if hosts != [ORIGIN[8:].encode("ascii")] or scope["scheme"] != "https":
            response = Response(status_code=403)
        elif path.startswith("/api/"):
            if (method in ("GET", "HEAD")
                    or method == "POST" and (path in ("/api/v1/auth/login", "/api/v1/auth/logout",
                                                      campaign + "/creative-jobs")
                                             or re.fullmatch(campaign + r"/creative-jobs/[0-9a-f-]{36}/cancel", path))
                    or method == "PATCH" and re.fullmatch(campaign + r"/creative-variants/[0-9a-f-]{36}/review", path)):
                return await app(scope, receive, send)
            response = Response(status_code=403)
        elif method == "GET":
            name = path[1:] if Path(path).suffix else "index.html"
            response = (Response(files[name], media_type=mime[Path(name).suffix], headers={
                "Content-Security-Policy": FrontendFiles.csp, "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            }) if name in files else Response(status_code=404))
        else:
            response = Response(status_code=403)
        await response(scope, receive, send)

    return handle


def claim(engine, grant, plan, launched, nonce):
    with engine.connect() as db:
        job = db.execute(select(jobs).join(reservations, reservations.c.job_id == jobs.c.id).join(
            container_attempts, container_attempts.c.reservation_id == reservations.c.id,
        ).where(
            *creative.scoped(jobs, grant.business, grant.campaign),
            *creative.scoped(reservations, grant.business, grant.campaign),
            jobs.c.id == launched, jobs.c.plan_id == plan, jobs.c.state == "running",
            jobs.c.fence == container_attempts.c.fence, container_attempts.c.nonce == nonce,
            container_attempts.c.phase == "reserved", reservations.c.released_at.is_(None),
            reservations.c.local_image_profile_digest == REAL_CONTAINER_CANDIDATE.digest,
        )).mappings().one()
    grant.claim_dispatch(business=job["business_id"], campaign=job["campaign_id"], actor=job["actor_id"],
                         plan=job["plan_id"], job=job["id"], fence=job["fence"], nonce=nonce, attempt=job["attempt"])


def admission(grant, plan, adapter, original, start):
    mutex = Lock()
    used = False

    def admit(db, tenant, campaign, options, key, *, retry_of=None):
        nonlocal used
        if (tenant.business_id != grant.business or tenant.user_id != grant.operator or campaign.id != grant.campaign
                or options.plan_id != plan or options.locale != "en" or options.ratio != "1:1"
                or any(v is not None for v in (options.duration_seconds, options.input_asset_id,
                                              options.revision_request_id, retry_of))):
            raise HTTPException(403, "Outside approved browser scope")
        with mutex:
            grant.check()
            if used:
                raise HTTPException(409, "Single attempt already submitted")
            record = original(db, tenant, campaign, options, key, container=adapter)
            used = True
            start(record["id"])
            return record

    return admit


def test_single_browser_draft(monkeypatch, provider):
    grant = read_browser(Path(os.environ["MP_BROWSER_ENVELOPE"]))
    a = grant.approval
    deadline = monotonic() + base.launched_deadline(a) - time() - 60
    proof = target(grant)
    model = Path(os.environ.pop("MP_BROWSER_MODEL"))
    password_hash = os.environ.pop("MP_BROWSER_OWNER_HASH")
    digest, files = frontend_files(a.root)
    if digest != grant.ui_sha256 or any(grant.media.iterdir()) or monotonic() >= deadline:
        raise ValueError("Unexpected browser setup")

    def checkpoint(_stage):
        grant.check()
        if monotonic() >= deadline:
            raise TimeoutError("Browser work budget exhausted")

    url = postgres_test_url()
    store = LocalAssetStore(grant.media)
    monkeypatch.setattr(settings, "creative_demo_enabled", True)
    monkeypatch.setattr(settings, "creative_storage_root", grant.media)
    retain = True
    with isolated_postgres_schema(preflight=proof, retain=lambda: retain) as (_, engine):
        config = Config("alembic.ini")
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        plan = seed(engine, grant, password_hash)

        def database():
            with Session(engine) as db:
                yield db

        monkeypatch.setitem(app.dependency_overrides, get_db, database)
        launched = Event()

        class BrowserAdapter(GpuTestContainerAdapter):
            def _assert_review(self):
                current = read_browser(self.review_file)
                if current != grant:
                    raise ValueError("Browser grant changed")
                base.launched_deadline(current.approval)
                _match_preflight(a, self.preflight, self.url, self.root)

            @contextmanager
            def _execution(self, docker, nonce):
                with super()._execution(docker, nonce) as execution:
                    claim(engine, grant, plan, job, nonce)
                    yield execution

        with _verified_stage(proof, url, a.root, deadline, model) as (copy, review, adapters):
            adapter = BrowserAdapter(REAL_CONTAINER_CANDIDATE, grant.business, review, proof, url, a.path,
                                     a.root, copy, deadline)
            adapters.append(adapter)
            job = future = None

            def start(ident):
                nonlocal job, future
                job = ident
                future = pool.submit(creative.process_one, engine, store, checkpoint=checkpoint, container=adapter)
                launched.set()

            monkeypatch.setattr(creative, "admit", admission(grant, plan, adapter, creative.admit, start))
            if read_browser(a.path) != grant:
                raise ValueError("Browser grant changed")
            with ThreadPoolExecutor(max_workers=1) as pool, serve_loopback(
                private_app(grant, files), a.root / "https.pem", base._external(a.root / "https.key"),
                monkeypatch, port=18443,
            ) as origin:
                print("Disposable private browser ready at", origin, flush=True)
                if not launched.wait(max(0, deadline - monotonic())) or not future.result():
                    raise RuntimeError("No completed worker attempt")
                with engine.connect() as db:
                    if adapter.pending or db.scalar(select(reservations.c.id).where(creative.ACTIVE_LOCAL_IMAGE_SLOT)):
                        raise RuntimeError("Preserve unresolved container and reservation")
                    status = db.scalar(select(jobs.c.state).where(jobs.c.id == job))
                if status != "completed":
                    raise RuntimeError("No draft produced. Preserve evidence for reconciliation.")
                # A decision must come through the existing owner-only review endpoint.
                while monotonic() < deadline:
                    with engine.connect() as db:
                        decision = db.execute(select(variants.c.review_status)).scalar_one()
                    if decision != "draft":
                        retain = False
                        return
                    Event().wait(1)
                raise TimeoutError("No manual review received")
