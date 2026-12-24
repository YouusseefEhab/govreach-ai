"""Operator-only, single signed browser case. Never part of normal pytest discovery."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Queue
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
from app.models.creative import assets, container_attempts, jobs, objects, plans, reservations, variants
from app.product_photos import FIRST_PHOTO, NEGATIVE, STEPS
from app.services import creative
from browser_e2e import FrontendFiles, serve_loopback
from local_ai_linux import stage3e_approval as base
from local_ai_linux.browser_approval import ORIGIN, frontend_files, read_browser
from local_ai_linux.browser_run import target
from local_ai_linux.gpu_worker_adapter import GpuTestContainerAdapter, _match_preflight, _verified_stage
from local_ai_linux.local_mvp import read_local_mvp
from postgres_integration import isolated_postgres_schema, postgres_test_url


def seed(engine, grant, password_hash):
    email = "owner@browser.example.test"
    product = grant.photo
    objective = "Show the foam and latte art" if product == FIRST_PHOTO else "Show the advertised product"
    with Session(engine) as db, db.begin():
        user = User(id=grant.operator, email=email, email_normalized=email, password_hash=password_hash,
                    email_verified_at=datetime.now(timezone.utc))
        business = Business(id=grant.business, display_name="Synthetic Bakery" if product == FIRST_PHOTO else "Synthetic Shop")
        db.add(Membership(user=user, business=business, role="owner"))
        db.flush()
        language = "both" if grant.includes_video else "english"
        db.add(Campaign(id=grant.campaign, business_id=grant.business, campaign_type="marketing", domain="marketing",
                        title=product.offer + " photograph", business_name=business.display_name, language=language,
                        offer_summary=product.offer, objective=objective,
                        target_audience="Synthetic visitors", status="draft", channels=[]))
        db.flush()
        plan = grant.plan
        snapshot = {"version": 2, "theme": "blue", "locale": language, "business_name": business.display_name,
                    "offer": product.offer, "objective": objective, "signed_photo": True,
                    "photo_direction_sha256": sha256(product.direction.encode("ascii")).hexdigest(),
                    "audience": "Synthetic visitors", "brief": ""}
        if grant.includes_video:
            # The signed commit fixes these strings. No browser-provided copy.
            snapshot.update(
                video_english_copy=creative.validate_copy("Coffee at the bakery", "Visit Synthetic Bakery for a cup of coffee.", rtl=False),
                arabic_copy=creative.validate_arabic_copy("قهوة في المخبز", "تعالى جرّب القهوة في Synthetic Bakery."),
                arabic_copy_source="editor",
            )
        db.execute(plans.insert().values(
            id=plan, revision=1, author_id=grant.operator, business_id=grant.business, campaign_id=grant.campaign,
            snapshot=snapshot, created_at=datetime.now(timezone.utc),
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


def admission(grant, plan, adapter, original, start, start_video=None):
    mutex = Lock()
    image_job = None
    followup_used = False

    def admit(db, tenant, campaign, options, key, *, retry_of=None):
        nonlocal image_job, followup_used
        if (tenant.business_id != grant.business or tenant.user_id != grant.operator or campaign.id != grant.campaign
                or options.plan_id != plan or options.ratio != "1:1"
                or options.revision_request_id is not None or retry_of is not None):
            raise HTTPException(403, "Outside approved browser scope")
        with mutex:
            grant.check()
            if options.duration_seconds is not None:
                if (not grant.includes_video or start_video is None or image_job is None
                        or options.duration_seconds != 10 or options.locale not in ("en", "ar-EG")
                        or options.input_asset_id is None):
                    raise HTTPException(403, "Outside approved video scope")
                if followup_used:
                    raise HTTPException(409, "Single video already submitted")
                if not db.scalar(select(variants.c.id).where(
                    *creative.scoped(variants, grant.business, grant.campaign), variants.c.job_id == image_job,
                    variants.c.asset_id == options.input_asset_id, variants.c.review_status == "approved",
                )):
                    raise HTTPException(403, "Approved source image required")
                record = original(db, tenant, campaign, options, key)
                followup_used = True
                start_video(record["id"])
                return record
            if options.locale != "en" or options.input_asset_id is not None:
                raise HTTPException(403, "Outside approved image scope")
            if image_job is not None:
                if not grant.includes_branding or followup_used or start_video is None:
                    raise HTTPException(409, "Single attempt already submitted")
                source = db.scalar(select(variants.c.asset_id).where(
                    *creative.scoped(variants, grant.business, grant.campaign),
                    variants.c.job_id == image_job, variants.c.review_status == "approved",
                    variants.c.reviewed_by == grant.operator,
                ))
                if not source:
                    raise HTTPException(409, "Review the raw photograph first")
                # The signed second POST binds the approved raw asset server-side.
                record = original(db, tenant, campaign, options.model_copy(update={"input_asset_id": source}),
                                  key, brand_photo=True)
                followup_used = True
                start_video(record["id"])
                return record
            record = original(db, tenant, campaign, options, key, container=adapter)
            image_job = record["id"]
            start(image_job)
            return record

    return admit


def photo_provenance(events, job, pixels_digest, product):
    profile = REAL_CONTAINER_CANDIDATE
    actual, seed = events["photo"]
    elapsed, allocated, reserved, device = events["image"]
    expected = int.from_bytes(sha256(job.bytes + bytes.fromhex(profile.digest)).digest()[:8], "big")
    if (actual != product or seed != expected & creative.MAX_SEED or events["removed"] != (0, 0)
            or events["sandbox"] != (3, 0, 7) or not events["loaded"]
            or not 0 < allocated <= reserved or not elapsed > 0 or not device > 0):
        raise ValueError("Missing or inconsistent image evidence")
    return dict(provider="Stable Diffusion 1.5 / Diffusers CUDA", model_revision=profile.model_revision,
                image=profile.image, profile=profile.digest, job=str(job), prompt=product.direction,
                prompt_source="signed owner direction" if product != FIRST_PHOTO else "owner brief", negative_prompt=NEGATIVE, seed=seed, steps=STEPS, guidance=7.5,
                size=[512, 512], precision="FP16", batch_size=1, inference_ms=elapsed,
                peak_allocated_bytes=allocated, peak_reserved_bytes=reserved, device_sample_max_bytes=device,
                checker="passed (required by pinned IMAGE response)", raw_png_sha256=pixels_digest)


def record_result(db, grant, job, events, store, raw):
    grant.check()
    scope = grant.business, grant.campaign
    variant = db.execute(select(variants).where(
        *creative.scoped(variants, *scope), variants.c.job_id == job,
    )).mappings().one()
    asset = creative.row(db, assets, *scope, variant["asset_id"])
    obj = creative.row(db, objects, *scope, asset["object_id"])
    if (obj["state"] != "sealed" or obj["job_id"] != job or asset["mime_type"] != "image/png"
            or asset["kind"] != "generated" or asset["deleted_at"] is not None):
        raise ValueError("Invalid private photo binding")
    png = store.read(obj["id"], obj["digest"], obj["size"])
    if raw:
        if (asset["width"], asset["height"]) != (512, 512):
            raise ValueError("Unexpected private photo dimensions")
        proof = photo_provenance(events, job, obj["digest"], grant.photo)
    else:
        source = db.execute(select(creative.job_inputs).where(
            *creative.scoped(creative.job_inputs, *scope), creative.job_inputs.c.job_id == job,
        )).mappings().one()
        proof = dict(job=str(job), branded_png_sha256=obj["digest"], provider="CPU composition",
                     raw_asset_id=str(source["asset_id"]), raw_png_sha256=source["asset_digest"])
    proof.update(asset_id=str(asset["id"]), variant_id=str(variant["id"]), bytes=len(png))
    # The signed root is private. The HTTPS server serves only the static UI
    # allowlist and authenticated API. Never record credentials or device IDs.
    name = "raw-photo.json" if raw else "branded-photo.json"
    with (grant.approval.root / name).open("x", encoding="utf8") as stream:
        json.dump(proof, stream, sort_keys=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    print(f"Private {name} saved. Inspect the draft before deciding.", flush=True)


def test_single_browser_draft(monkeypatch, provider):
    policy = os.environ.pop("MP_BROWSER_LOCAL_MVP", None)
    if policy not in (None, "1"):
        raise ValueError("Unknown browser authorization policy")
    read_grant = read_local_mvp if policy == "1" else read_browser
    grant = read_grant(Path(os.environ["MP_BROWSER_ENVELOPE"]))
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
    monkeypatch.setattr(settings, "creative_video_enabled", grant.includes_video)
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
        launched = Queue(maxsize=2)

        class BrowserAdapter(GpuTestContainerAdapter):
            approved_photo = grant.photo

            def _assert_review(self):
                current = read_grant(self.review_file)
                if current != grant:
                    raise ValueError("Browser grant changed")
                base.launched_deadline(current.approval)
                _match_preflight(a, self.preflight, self.url, self.root)
                return current.approval.gpu_uuid

            @contextmanager
            def _execution(self, docker, nonce):
                with super()._execution(docker, nonce) as execution:
                    claim(engine, grant, plan, image_job, nonce)
                    yield execution

        with _verified_stage(proof, url, a.root, deadline, model) as (copy, review, adapters):
            events = {}

            def metrics(event, values):
                events[event] = values
                if event == "sandbox":
                    filters, apparmor, landlock = values
                    print(f"Pre-load isolation: seccomp_filters={filters} apparmor={apparmor} landlock_abi={landlock}", flush=True)
                elif event in ("loaded", "image"):
                    ms, allocated, reserved, device = values
                    print(f"{event}: ms={ms} peak_allocated_bytes={allocated} peak_reserved_bytes={reserved} "
                          f"device_sample_max_bytes={device}", flush=True)
                elif event == "removed":
                    print(f"GPU container removed: exit={values[0]} oom={values[1]}", flush=True)

            adapter = BrowserAdapter(REAL_CONTAINER_CANDIDATE, grant.business, review, proof, url, a.path,
                                     a.root, copy, deadline, observe=metrics)
            adapters.append(adapter)
            image_job = None

            def start(ident):
                nonlocal image_job
                image_job = ident
                launched.put_nowait(ident)

            monkeypatch.setattr(creative, "admit", admission(grant, plan, adapter, creative.admit, start, launched.put_nowait))
            if read_grant(a.path) != grant:
                raise ValueError("Browser grant changed")
            with ThreadPoolExecutor(max_workers=1) as pool, serve_loopback(
                private_app(grant, files), a.root / "https.pem", base._external(a.root / "https.key"),
                monkeypatch, port=18443,
            ) as origin:
                print("Disposable private browser ready at", origin, flush=True)
                for index in range(2 if grant.includes_video or grant.includes_branding else 1):
                    job = launched.get(timeout=max(0, deadline - monotonic()))
                    checkpoint("before_worker")
                    # Only the first task receives an inference adapter.
                    worker = adapter if index == 0 else None
                    if not pool.submit(creative.process_one, engine, store, checkpoint=checkpoint, container=worker).result():
                        raise RuntimeError("No completed worker attempt")
                    with engine.connect() as db:
                        if adapter.pending or db.scalar(select(reservations.c.id).where(creative.ACTIVE_LOCAL_IMAGE_SLOT)):
                            raise RuntimeError("Preserve unresolved container and reservation")
                        if db.scalar(select(jobs.c.state).where(jobs.c.id == job)) != "completed":
                            raise RuntimeError("No draft produced. Preserve evidence for reconciliation.")
                        if index == 0 or grant.includes_branding:
                            record_result(db, grant, job, events, store, index == 0)
                    while monotonic() < deadline:
                        with engine.connect() as db:
                            decision = db.execute(select(variants.c.review_status).where(variants.c.job_id == job)).scalar_one()
                        if decision != "draft":
                            break
                        Event().wait(1)
                    else:
                        raise TimeoutError("No manual review received")
                    print(f"Owner review: {decision}", flush=True)
                    if decision != "approved":
                        break
                    if index == 0 and grant.includes_branding:
                        print("Raw approved. Submit one square image again for CPU branding only.", flush=True)
                retain = False
