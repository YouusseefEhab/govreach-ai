"""Tenant-scoped image admission, work leases, and recoverable storage publication."""

import base64
from datetime import timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
from uuid import UUID, uuid4

from fastapi import HTTPException
from PIL import Image
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.recovery_guard import require_released_database
from app.creative_background import MAX_SEED, BackgroundRequest, VisualPalette, VisualSubject
from app.creative_container_profile import ATTEMPT_SECONDS, ReviewedGpuTest
from app.creative_local_image import (
    LocalImageCanceled, LocalImageFailed, LocalImageUnavailable, LocalImageUncertain,
    render_fake, verified_profile, verify_demo_database,
)
from app.creative_media import (
    REFERENCE_MAX_BYTES, InvalidImage, arabic_copy_available, compose_creative, normalize, validate_arabic_copy, validate_copy,
)
from app.creative_storage import AssetStore, StorageError
from app.product_photos import FIRST_PHOTO, PhotoRequest, Product
from app.creative_video import DockerSandbox, InvalidVideo, TemplateVideoProvider, VideoExecutionUncertain, VideoProvider
from app.models.creative import (
    ACTIVE_LOCAL_IMAGE_SLOT, assets, container_attempts, job_inputs, jobs, objects, plans, quota, reservations, reviews,
    revision_links, variants,
)
from app.providers.text import GenerationError
from app.repositories.campaign import get_campaign_for_update
from app.repositories.generated_content import recent_approved_contents
from app.services import auth, security_audit
from app.services.provider_input import validate_provider_inputs
from app.services.tenant import BusinessNotFound, PermissionDenied, get_tenant, require_role


LEASE_SECONDS = 60
TERMINAL = ("completed", "failed", "canceled", "ambiguous")
ARABIC_COPY_REQUIRED = "Save a new creative plan with an Arabic headline and description, or approve suitable Arabic campaign text."


class ArabicCopyRequired(Exception):
    pass


def scoped(table, business_id, campaign_id):
    return table.c.business_id == business_id, table.c.campaign_id == campaign_id


def _available_image_profile(db, container=None):
    if container is not None:
        # Neither the deployed API nor the worker installs container adapters.
        if (settings.creative_image_backend != "pillow"
                or settings.app_env != "development" or settings.auth_registration_enabled
                or not settings.creative_demo_enabled):
            raise LocalImageUnavailable
        connection = db.connection()
        real = container.profile.mode == "gpu"
        if real:
            review = getattr(container, "review", None)
            if (type(review) is not ReviewedGpuTest or connection.dialect.name != "postgresql"
                    or settings.pilot_process is not None or settings.auth_smtp is not None
                    or settings.auth_mail_transport == "smtp" or settings.auth_mail_smtp_file is not None
                    or settings.gemini_api_key.get_secret_value()):
                raise LocalImageUnavailable
            try:
                digest = review.require_profile(container.profile)
            except ValueError:
                raise LocalImageUnavailable from None
        elif container.profile.mode != "fake":
            raise LocalImageUnavailable
        if connection.dialect.name == "postgresql":
            identity = connection.execute(text("SELECT pg_catalog.current_database(), pg_catalog.current_schema()")).one()
            if (connection.dialect.driver != "psycopg" or identity[0] != "marketpilot_integration_test"
                    or not re.fullmatch(r"marketpilot_it_[0-9a-f]{32}", identity[1] or "")
                    or connection.connection.driver_connection.info.hostaddr not in {"127.0.0.1", "::1"}):
                raise LocalImageUnavailable
            if real:
                if connection.connection.driver_connection.info.port != review.port:
                    raise LocalImageUnavailable
                system_id = connection.scalar(text("SELECT system_identifier::text FROM pg_catalog.pg_control_system()"))
                if system_id != review.system_id:
                    raise LocalImageUnavailable
                return digest
        elif connection.dialect.name != "sqlite":
            raise LocalImageUnavailable
        return container.profile.digest
    if settings.creative_image_backend == "pillow":
        return None
    digest = verified_profile(settings)
    verify_demo_database(db.connection())
    return digest


def _image_business(container):
    return settings.creative_local_image_business_id if container is None else container.business_id


def _admission_profile(db, scope, options, retry_of, container):
    if options.duration_seconds is not None or options.input_asset_id is not None:
        return None
    try:
        if retry_of is not None:
            original = db.execute(select(reservations.c.local_image_profile_digest).where(
                *scoped(reservations, *scope), reservations.c.job_id == retry_of,
            )).one_or_none()
            if original is None:
                raise LocalImageUnavailable
            if original[0] is None:
                return None
            if scope[0] != _image_business(container) or original[0] != _available_image_profile(db, container):
                raise LocalImageUnavailable
            return original[0]
        if scope[0] == _image_business(container):
            return _available_image_profile(db, container)
    except LocalImageUnavailable:
        raise HTTPException(503, "Local image profile is unavailable") from None
    return None


def row(db, table, business_id, campaign_id, key, *, lock=False):
    statement = select(table).where(*scoped(table, business_id, campaign_id), table.c.id == key)
    if lock:
        statement = statement.with_for_update()
    found = db.execute(statement).mappings().one_or_none()
    if found is None:
        raise HTTPException(404, "Creative resource not found")
    return found


def clock(db):
    if db.get_bind().dialect.name == "postgresql":
        return db.scalar(select(func.clock_timestamp())).astimezone(timezone.utc)
    return auth.utc_now()


def guard(db):
    if db.get_bind().dialect.name == "postgresql":
        require_released_database(db.connection())


def gate(db, *, video=False) -> None:
    # Lock one row across independent worker and API connections. Bind a common policy
    # so conflicting deployments cannot silently multiply quotas.
    limits = settings.creative_video_limits if video else settings.creative_limits
    policy = quota.c.video_policy_digest if video else quota.c.policy_digest
    digest = sha256(limits.model_dump_json().encode()).hexdigest()
    result = db.execute(update(quota).where(quota.c.id == 1).values(
        {policy: func.coalesce(policy, digest)},
    ).returning(policy)).scalar_one_or_none()
    if result != digest:
        raise HTTPException(503, "Creative quota unavailable")


def _check_counts(db, actor, business, *, day=None, video=False, units=1):
    limits = settings.creative_video_limits if video else settings.creative_limits
    active = day is None
    condition = (reservations.c.slot_at.is_not(None) & reservations.c.released_at.is_(None)
                 if active else reservations.c.utc_day == day)
    measure = func.sum(reservations.c.work_units) if video and not active else func.count()
    kind = reservations.c.work_units > 1 if video else reservations.c.work_units == 1
    counts = db.execute(select(
        measure.filter(reservations.c.actor_id == actor),
        measure.filter(reservations.c.business_id == business),
        measure,
    ).where(condition, kind)).one()
    caps = ((limits.user_active, limits.business_active, limits.global_active) if active
            else (limits.user_daily, limits.business_daily, limits.global_daily))
    return any((count or 0) + units > cap for count, cap in zip(counts, caps))


def _check_storage_capacity(db, business):
    local, total = db.execute(select(
        func.count().filter(objects.c.business_id == business), func.count(),
    ).where(objects.c.state != "deleted")).one()
    if local >= 150 or total >= 600:
        raise HTTPException(429, "Creative storage limit reached")


def make_plan(db, tenant, campaign, options):
    snapshot = {
        "version": 2, "theme": options.theme, "business_name": campaign.business_name or campaign.title,
        "offer": campaign.offer_summary or "", "brief": campaign.brief or "", "audience": campaign.target_audience or "",
        "objective": campaign.objective, "locale": campaign.language,
    }
    try:
        validate_provider_inputs(snapshot)
    except GenerationError:
        raise HTTPException(422, "Remove credential-like text before saving the creative plan") from None
    if len(json.dumps(snapshot).encode()) > 8192:
        raise HTTPException(422, "Creative plan is too large")
    if options.arabic_copy is not None:
        if campaign.language == "english":
            raise HTTPException(422, "Arabic copy requires Arabic to be enabled for the campaign")
        try:
            provided = options.arabic_copy.model_dump()
            validate_provider_inputs(provided)
            snapshot.update(arabic_copy=validate_arabic_copy(**provided), arabic_copy_source="editor")
        except GenerationError:
            raise HTTPException(422, "Remove credential-like text before saving the creative plan") from None
        except InvalidImage:
            raise HTTPException(422, "Enter an Arabic headline and description that fit the image. Shorten the copy if needed.") from None
        if len(json.dumps(snapshot).encode()) > 8192:
            raise HTTPException(422, "Creative plan is too large")
    elif campaign.language in {"both", "arabic"}:
        for source in recent_approved_contents(db, tenant.business_id, campaign.id, "arabic"):
            if not isinstance(source.content, dict):
                continue
            try:
                copy = validate_arabic_copy(source.content.get("headline"), source.content.get("awareness_message"))
                validate_provider_inputs(copy)
            except (InvalidImage, GenerationError):
                continue
            with_copy = {**snapshot, "arabic_copy": copy, "arabic_copy_source": "approved", "arabic_content_id": source.id}
            if len(json.dumps(with_copy).encode()) <= 8192:
                snapshot = with_copy
                break
    english = (recent_approved_contents(db, tenant.business_id, campaign.id, "english")
               if campaign.language in {"both", "english"} else [])
    if options.english_video_copy is not None:
        require_role(tenant, "owner")
        if not settings.creative_video_enabled or campaign.language == "arabic":
            raise HTTPException(422, "English video copy is unavailable for this campaign")
        try:
            provided = options.english_video_copy.model_dump()
            validate_provider_inputs(provided)
            snapshot["video_english_copy"] = validate_copy(**provided, rtl=False)
        except (InvalidImage, GenerationError):
            raise HTTPException(422, "Enter suitable English video copy without credentials") from None
        if len(json.dumps(snapshot).encode()) > 8192:
            raise HTTPException(422, "Creative plan is too large")
    elif settings.creative_video_enabled and campaign.language in {"both", "english"}:
        for source in english:
            if not isinstance(source.content, dict):
                continue
            try:
                copy = validate_copy(source.content.get("headline"), source.content.get("awareness_message"), rtl=False)
                validate_provider_inputs(copy)
            except (InvalidImage, GenerationError):
                continue
            with_copy = {**snapshot, "video_english_copy": copy, "video_english_content_id": source.id}
            if len(json.dumps(with_copy).encode()) <= 8192:
                snapshot = with_copy
                break
    # Bind an approved, campaign-specific English proposal to this revision.
    # Dispatch still requires an exact independent match to the signed photo.
    for source in english:
        product = _approved_product(snapshot, source)
        if product:
            bound = {**snapshot, "photo_content_id": source.id,
                     "photo_direction_sha256": sha256(product.direction.encode("ascii")).hexdigest()}
            if len(json.dumps(bound).encode()) <= 8192:
                snapshot = bound
            break
    revision = (db.scalar(select(func.max(plans.c.revision)).where(
        *scoped(plans, tenant.business_id, campaign.id),
    )) or 0) + 1
    auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
    saved = db.execute(plans.insert().values(
        id=uuid4(), business_id=tenant.business_id, campaign_id=campaign.id, author_id=tenant.user_id,
        revision=revision, snapshot=snapshot, created_at=clock(db),
    ).returning(plans)).mappings().one()
    security_audit.append(db, "creative_plan_created", actor=tenant.user_id, business=tenant.business_id)
    db.commit()
    return saved


def _approved_product(snapshot, source):
    from app.providers.ollama import DIGEST, MODEL

    data = source.input_snapshot
    if (source.provider != "ollama" or source.model != MODEL or source.language != "english"
            or source.review_status != "approved" or not isinstance(data, dict)
            or not isinstance(data.get("inference"), dict) or data["inference"].get("digest") != DIGEST
            or not isinstance(source.content, dict) or data.get("offer_summary") != snapshot["offer"]
            or data.get("business_name") != snapshot["business_name"] or data.get("objective") != snapshot["objective"]
            or (data.get("brief") or "") != snapshot["brief"]):
        return None
    try:
        direction = source.content.get("image_prompt")
        validate_provider_inputs({"image_prompt": direction})
        return Product(snapshot["offer"].split("|")[0].strip(), direction)
    except (GenerationError, ValueError):
        return None


def _local_subject(snapshot, container):
    if container is None or container.profile.mode != "gpu":
        return VisualSubject.ABSTRACT
    # Only the signed operator can supply the visual direction. A matching
    # campaign proposal cannot independently grant permission to dispatch.
    product = getattr(container, "approved_photo", FIRST_PHOTO)
    if type(product) is Product and snapshot["offer"].split("|")[0].strip() == product.offer:
        digest = sha256(product.direction.encode("ascii")).hexdigest()
        if (snapshot.get("photo_direction_sha256") == digest
                and (snapshot.get("photo_content_id") or snapshot.get("signed_photo") is True)):
            return product
        if product == FIRST_PHOTO and snapshot["offer"] == product.offer and "photo_direction_sha256" not in snapshot:
            return product
    raise LocalImageUnavailable("No matching authorized product photo")


def admit(db, tenant, campaign, options, key, *, retry_of=None, container=None, brand_photo=False):
    duration = options.duration_seconds
    video = duration is not None
    if video and not settings.creative_video_enabled:
        raise HTTPException(503, "Synthetic video is unavailable")
    plan = row(db, plans, tenant.business_id, campaign.id, options.plan_id)
    languages = {"both": {"en", "ar-EG"}, "arabic": {"ar-EG"}, "english": {"en"}}
    if options.locale not in languages.get(plan["snapshot"]["locale"], set()):
        raise HTTPException(422, "Creative locale is not enabled for this plan")
    excluded = {"duration_seconds"} if not video else set()
    if options.revision_request_id is None:
        excluded.add("revision_request_id")
    fingerprint = sha256(json.dumps(
        [campaign.id, options.model_dump(mode="json", exclude=excluded), str(retry_of) if retry_of else None],
        sort_keys=True,
    ).encode()).hexdigest()
    gate(db, video=video)
    auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
    existing = db.execute(select(jobs).where(
        jobs.c.business_id == tenant.business_id, jobs.c.actor_id == tenant.user_id, jobs.c.idempotency_key == key,
    )).mappings().one_or_none()
    if existing is not None:
        if existing["request_hash"] != fingerprint:
            raise HTTPException(409, "Idempotency key is already in use")
        db.commit()
        return existing
    if options.locale == "ar-EG" and not arabic_copy_available(plan["snapshot"]):
        raise HTTPException(422, ARABIC_COPY_REQUIRED)
    if video and options.locale == "en" and "video_english_copy" not in plan["snapshot"]:
        raise HTTPException(422, "Save a new plan with owner-reviewed English video copy or approve suitable English campaign text")
    scope = (tenant.business_id, campaign.id)
    if options.revision_request_id is not None:
        event = row(db, reviews, *scope, options.revision_request_id)
        if event["decision"] != "changes_requested":
            raise HTTPException(422, "Select a creative revision request")
        original = row(db, variants, *scope, event["variant_id"])
        original_job = row(db, jobs, *scope, original["job_id"])
        if video != (original_job["duration_seconds"] is not None):
            raise HTTPException(422, "A creative revision must use the original media format")
    source = None
    if brand_photo and (video or retry_of or container or not options.input_asset_id or options.ratio != "1:1"):
        raise HTTPException(409, "Invalid photo composition")
    if options.input_asset_id is not None:
        source = _image_source(db, scope, options.input_asset_id, video=video, brand_photo=brand_photo)
    image_profile = _admission_profile(db, scope, options, retry_of, container)
    if container is not None and container.profile.mode == "gpu" and not image_profile:
        raise HTTPException(409, "A reviewed GPU reservation is required")
    if image_profile:
        if options.ratio != "1:1" and container is not None and container.profile.mode == "gpu":
            raise HTTPException(422, "Reviewed photos require a square plan")
        try:
            _local_subject(plan["snapshot"], container)
        except LocalImageUnavailable:
            raise HTTPException(422, "No reviewed image subject matches this offer") from None
    now = clock(db)
    if _check_counts(db, tenant.user_id, tenant.business_id, day=now.date(), video=video, units=duration or 1):
        raise HTTPException(429, "Daily creative quota reached")
    ident = uuid4()
    saved = db.execute(jobs.insert().values(
        id=ident, business_id=tenant.business_id, campaign_id=campaign.id, plan_id=options.plan_id,
        actor_id=tenant.user_id, session_id=tenant.session_id, idempotency_key=key, request_hash=fingerprint,
        locale=options.locale, ratio=options.ratio, duration_seconds=duration,
        state="queued", created_at=now, retry_of=retry_of,
    ).returning(jobs)).mappings().one()
    if options.revision_request_id is not None:
        db.execute(revision_links.insert().values(
            business_id=tenant.business_id, campaign_id=campaign.id, job_id=ident, review_id=options.revision_request_id,
        ))
    if options.input_asset_id:
        db.execute(job_inputs.insert().values(
            business_id=tenant.business_id, campaign_id=campaign.id, job_id=ident, asset_id=options.input_asset_id,
            asset_digest=source["digest"] if video or brand_photo else None,
        ))
    db.execute(reservations.insert().values(
        id=uuid4(), business_id=tenant.business_id, campaign_id=campaign.id,
        job_id=ident, actor_id=tenant.user_id, utc_day=now.date(), work_units=duration or 1,
        local_image_profile_digest=image_profile,
    ))
    security_audit.append(db, "creative_job_admitted", actor=tenant.user_id, business=tenant.business_id)
    db.commit()
    return saved


def end(db, ident, state, now, *, error=None):
    db.execute(jobs.update().where(jobs.c.id == ident).values(
        state=state, finished_at=now, error_code=error, fence=None, lease_until=None,
    ))


def _image_source(db, scope, asset_id, *, video, brand_photo=False):
    asset = row(db, assets, *scope, asset_id)
    if asset["deleted_at"] is not None or asset["mime_type"] != "image/png":
        raise HTTPException(404, "Creative input is unavailable")
    if brand_photo and asset["kind"] != "generated":
        raise HTTPException(404, "Generated photo required")
    if asset["kind"] != "upload" and (not (video or brand_photo) or not db.scalar(select(variants.c.id).where(
        *scoped(variants, *scope), variants.c.asset_id == asset_id, variants.c.review_status == "approved",
    ))):
        raise HTTPException(404, "Creative input is unavailable")
    source = row(db, objects, *scope, asset["object_id"])
    if source["state"] != "sealed" or source["size"] > REFERENCE_MAX_BYTES:
        raise HTTPException(409, "Creative input is unavailable")
    return source


def _job_source(db, claim):
    scope = (claim["business_id"], claim["campaign_id"])
    saved = db.execute(select(job_inputs).where(*scoped(job_inputs, *scope), job_inputs.c.job_id == claim["id"])).mappings().one_or_none()
    if saved is None:
        return None
    video = claim["duration_seconds"] is not None
    photo = not video and saved["asset_digest"] is not None
    source = _image_source(db, scope, saved["asset_id"], video=video, brand_photo=photo)
    if (video or photo) and source["digest"] != saved["asset_digest"]:
        raise HTTPException(409, "Creative input is no longer available")
    return {**source, "brand_photo": photo}


def _authorize_worker(db, claim):
    if claim["session_id"] is None:
        raise auth.InvalidSession(auth.SessionFailure.EXPIRED)
    business, campaign_id = claim["business_id"], claim["campaign_id"]
    tenant = get_tenant(db, business, claim["actor_id"], claim["session_id"], for_write=True)
    if get_campaign_for_update(db, business, campaign_id) is None:
        raise HTTPException(404, "Creative resource not found")
    current = row(db, jobs, business, campaign_id, claim["id"], lock=True)
    if current["state"] != "running" or current["fence"] != claim["fence"] or current["cancel_at"] is not None:
        raise HTTPException(409, "Creative execution is no longer active")
    require_role(tenant, "editor")
    auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
    if auth.as_utc(current["lease_until"]) <= clock(db):
        raise HTTPException(409, "Creative execution lease expired")
    return current


def _claim(bind, container=None):
    with Session(bind) as db, db.begin():
        guard(db)
        profile = _available_image_profile(db, container)
        now = clock(db)
        # Treat any started execution as ambiguous until its process is known to have stopped.
        expired = db.execute(select(jobs.c.id, jobs.c.attempt).where(
            jobs.c.state == "running", jobs.c.lease_until <= now,
        ).limit(10).with_for_update(skip_locked=True)).all()
        for ident, attempt in expired:
            end(db, ident, "ambiguous" if attempt else "failed", now, error="worker_lost")
        eligible = [jobs.c.state == "queued"]
        if not settings.creative_video_enabled:
            eligible.append(jobs.c.duration_seconds.is_(None))
        accepted_profile = reservations.c.local_image_profile_digest.is_(None)
        if container is not None and container.profile.mode == "gpu":
            # Never take an ordinary template job on a signed photo dispatch.
            accepted_profile = False
        if profile and not db.scalar(select(reservations.c.id).where(ACTIVE_LOCAL_IMAGE_SLOT)):
            accepted_profile = or_(accepted_profile, (
                (reservations.c.local_image_profile_digest == profile)
                & (jobs.c.business_id == _image_business(container))
                & jobs.c.duration_seconds.is_(None)
            ))
        job = db.execute(select(jobs, reservations.c.local_image_profile_digest, reservations.c.id.label("reservation_id")).join(
            reservations, (reservations.c.job_id == jobs.c.id) & (reservations.c.business_id == jobs.c.business_id)
            & (reservations.c.campaign_id == jobs.c.campaign_id),
        ).where(*eligible, accepted_profile).order_by(
            jobs.c.duration_seconds.is_not(None), jobs.c.created_at, jobs.c.id,
        ).limit(1).with_for_update(of=jobs, skip_locked=True)).mappings().one_or_none()
        if job is None:
            return None
        fence = uuid4()
        lease_until = now + timedelta(seconds=LEASE_SECONDS)
        db.execute(jobs.update().where(jobs.c.id == job["id"]).values(state="running", fence=fence, lease_until=lease_until))
        return {**job, "fence": fence, "lease_until": lease_until}


def _prepare(bind, claim, container=None):
    with Session(bind) as db, db.begin():
        guard(db)
        _authorize_worker(db, claim)
        scope = (claim["business_id"], claim["campaign_id"])
        plan = row(db, plans, *scope, claim["plan_id"])
        if claim["locale"] == "ar-EG" and not arabic_copy_available(plan["snapshot"]):
            raise ArabicCopyRequired
        video = claim["duration_seconds"] is not None
        gate(db, video=video)
        _authorize_worker(db, claim)
        local = claim["local_image_profile_digest"]
        if local and (local != _available_image_profile(db, container) or claim["business_id"] != _image_business(container)):
            raise LocalImageUnavailable
        if (_check_counts(db, claim["actor_id"], claim["business_id"], video=video)
                or (local and db.scalar(select(reservations.c.id).where(ACTIVE_LOCAL_IMAGE_SLOT)))):
            db.execute(jobs.update().where(jobs.c.id == claim["id"]).values(state="queued", fence=None, lease_until=None))
            return None
        _check_storage_capacity(db, claim["business_id"])
        source = _job_source(db, claim)
        if local and (source is not None or video):
            raise LocalImageUnavailable
        if local:
            _authorize_worker(db, claim)
        object_id = uuid4()
        now = clock(db)
        db.execute(objects.insert().values(
            id=object_id, business_id=scope[0], campaign_id=scope[1], state="staged", created_at=now, job_id=claim["id"],
        ))
        db.execute(reservations.update().where(reservations.c.job_id == claim["id"]).values(slot_at=now))
        db.execute(jobs.update().where(jobs.c.id == claim["id"]).values(attempt=1))
        if local and container is not None:
            db.execute(container_attempts.insert().values(
                reservation_id=claim["reservation_id"], fence=claim["fence"], nonce=uuid4(), phase="reserved",
                deadline=now + timedelta(seconds=ATTEMPT_SECONDS),
            ))
        return object_id, plan["snapshot"], source


def run_image(snapshot, locale, ratio, source):
    # No repository environment or database credentials are passed into the codec subprocess.
    payload = json.dumps({"snapshot": snapshot, "locale": locale, "ratio": ratio,
                          "source": base64.b64encode(source).decode() if source else None}).encode()
    media = Path(__file__).resolve().parents[1] / "creative_media.py"
    environment = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ}
    completed = subprocess.run(
        [sys.executable, "-I", str(media)], input=payload, env=environment, capture_output=True, timeout=15, check=True,
    )
    return completed.stdout


def _dispose(bind, claim, object_id, state, *, error=None):
    with Session(bind) as db, db.begin():
        guard(db)
        current = db.execute(select(jobs).where(jobs.c.id == claim["id"]).with_for_update()).mappings().one_or_none()
        now = clock(db)
        attempt = _container_attempt(db, claim, lock=True) if claim["local_image_profile_digest"] else None
        if attempt and attempt["phase"] not in {"reserved", "stopped"}:
            state, error = "ambiguous", "local_image_unconfirmed"
        elif attempt and attempt["phase"] == "reserved":
            _container_update(db, claim, "reserved", phase="stopped")
        if current is not None and current["fence"] == claim["fence"]:
            end(db, claim["id"], "canceled" if state != "ambiguous" and current["cancel_at"] is not None else state,
                now, error=error)
        if state == "ambiguous":
            return
        if claim["local_image_profile_digest"] and (current is None or current["fence"] != claim["fence"]):
            return
        if object_id:
            db.execute(objects.update().where(objects.c.id == object_id, objects.c.state == "staged").values(
                state="delete_pending", delete_after=now,
            ))
        # Called only after a confirmed local terminal result, never from lease expiry.
        db.execute(reservations.update().where(
            reservations.c.job_id == claim["id"], reservations.c.slot_at.is_not(None), reservations.c.released_at.is_(None),
        ).values(released_at=now))


def _container_attempt(db, claim, *, lock=False):
    statement = select(container_attempts).where(
        container_attempts.c.reservation_id == claim["reservation_id"], container_attempts.c.fence == claim["fence"],
    )
    return db.execute(statement.with_for_update() if lock else statement).mappings().one_or_none()


def _container_update(db, claim, previous, **values):
    changed = db.execute(container_attempts.update().where(
        container_attempts.c.reservation_id == claim["reservation_id"], container_attempts.c.fence == claim["fence"],
        container_attempts.c.phase == previous,
    ).values(**values))
    if changed.rowcount != 1:
        raise LocalImageUncertain


def _render_container(bind, claim, request, container):
    # Every launch transition rechecks authority. Stop evidence has a separate
    # path since revocation and deletion must not prevent physical cleanup.
    def authorize(db):
        if bind.dialect.name == "postgresql":
            db.execute(text("SET LOCAL statement_timeout = '1000ms'"))
        guard(db)
        current = _authorize_worker(db, claim)
        attempt = _container_attempt(db, claim, lock=True)
        now = clock(db)
        if (current["attempt"] != 1 or attempt is None or now >= auth.as_utc(attempt["deadline"])
                or now >= auth.as_utc(current["lease_until"])):
            raise LocalImageCanceled
        auth.recheck_locked_session(db, claim["actor_id"], claim["session_id"])
        return attempt, now

    next_heartbeat = 0.0

    def active(*, force=False):
        nonlocal next_heartbeat
        if not force and monotonic() < next_heartbeat:
            return True
        try:
            with Session(bind) as db, db.begin():
                attempt, now = authorize(db)
                db.execute(jobs.update().where(jobs.c.id == claim["id"], jobs.c.fence == claim["fence"]).values(
                    lease_until=min(auth.as_utc(attempt["deadline"]), now + timedelta(seconds=LEASE_SECONDS)),
                ))
        except (LocalImageCanceled, auth.InvalidSession, BusinessNotFound, PermissionDenied, HTTPException, RuntimeError,
                SQLAlchemyError):
            return False
        next_heartbeat = monotonic() + 5
        return True

    def launching(phase, **identity):
        previous = {"creating": "reserved", "created": "creating", "running": "created"}[phase]
        with Session(bind) as db, db.begin():
            if phase != "created":
                authorize(db)
            _container_update(db, claim, previous, phase=phase, **identity)

    def cleanup(phase):
        previous = ("stopping",) if phase == "stopped" else ("created", "running")
        # Reap even if recording cleanup fails. Keep the slot unless a proof
        # can be committed against the exact original attempt.
        with Session(bind) as db, db.begin():
            attempt = _container_attempt(db, claim, lock=True)
            if attempt is None or attempt["phase"] not in previous:
                raise LocalImageUncertain
            _container_update(db, claim, attempt["phase"], phase=phase)

    with Session(bind) as db, db.begin():
        attempt, now = authorize(db)
        nonce = attempt["nonce"]
        deadline = monotonic() + (auth.as_utc(attempt["deadline"]) - now).total_seconds()
    return container.generate(request, nonce, deadline, active, launching, cleanup)


def recover_container(bind, container, reservation_id):
    """Explicit recovery of a lost attempt by exact engine and container identity."""
    def locate(db):
        guard(db)
        _available_image_profile(db, container)
        slot = db.execute(select(reservations).where(
            reservations.c.id == reservation_id, reservations.c.slot_at.is_not(None),
            reservations.c.released_at.is_(None), reservations.c.local_image_profile_digest == container.profile.digest,
            reservations.c.business_id == container.business_id,
        )).mappings().one_or_none()
        if slot is None:
            return None
        current = db.execute(select(jobs).where(jobs.c.id == slot["job_id"]).with_for_update()).mappings().one_or_none()
        if current and (current["state"] not in {"running", "ambiguous"} or (
                current["state"] == "running" and clock(db) < auth.as_utc(current["lease_until"]))):
            return None
        attempt = db.execute(select(container_attempts).where(
            container_attempts.c.reservation_id == reservation_id,
        ).with_for_update()).mappings().one_or_none()
        if attempt is None or (current and current["state"] == "running" and current["fence"] != attempt["fence"]):
            return None
        if db.scalar(select(reservations.c.id).where(
            reservations.c.id == reservation_id, reservations.c.released_at.is_(None),
        ).with_for_update()) is None:
            return None
        return slot, current, attempt

    with Session(bind) as db, db.begin():
        state = locate(db)
        if state is None:
            return False
        _, _, evidence = state
        if evidence["phase"] == "creating":
            # Start/create may have raced a daemon disconnect. An absence or
            # a name alone cannot establish what happened to this attempt.
            return False
    if evidence["phase"] not in {"reserved", "stopped"}:
        try:
            container.reap(evidence["daemon_id"], evidence["container_id"], evidence["nonce"])
        except LocalImageUncertain:
            return False
    with Session(bind) as db, db.begin():
        state = locate(db)
        if state is None:
            return False
        slot, current, attempt = state
        if attempt != evidence:
            return False
        now = clock(db)
        db.execute(container_attempts.update().where(
            container_attempts.c.reservation_id == reservation_id, container_attempts.c.fence == evidence["fence"],
        ).values(phase="stopped"))
        if current:
            end(db, slot["job_id"], "canceled" if current["cancel_at"] else "failed", now, error="worker_lost")
        db.execute(objects.update().where(objects.c.job_id == slot["job_id"], objects.c.state == "staged").values(
            state="delete_pending", delete_after=now,
        ))
        db.execute(reservations.update().where(reservations.c.id == reservation_id).values(released_at=now))
        return True


def _render_local_image(bind, claim, snapshot, container):
    def active():
        with Session(bind) as db, db.begin():
            if bind.dialect.name == "postgresql":
                db.execute(text("SET LOCAL statement_timeout = '500ms'"))
            guard(db)
            return db.scalar(select(jobs.c.id).where(
                *scoped(jobs, claim["business_id"], claim["campaign_id"]), jobs.c.id == claim["id"],
                jobs.c.state == "running", jobs.c.fence == claim["fence"], jobs.c.cancel_at.is_(None),
                jobs.c.lease_until > clock(db),
            )) is not None

    digest = claim["local_image_profile_digest"]
    seed = int.from_bytes(sha256(claim["id"].bytes + bytes.fromhex(digest)).digest()[:8]) & MAX_SEED
    subject = _local_subject(snapshot, container)
    if container is not None and container.profile.mode == "gpu":
        if claim["ratio"] != "1:1":
            raise LocalImageUnavailable
        frame = _render_container(bind, claim, PhotoRequest(subject, seed), container)
        return raw_photo(frame)
    request = BackgroundRequest(subject, VisualPalette(snapshot["theme"]), seed)
    if container is None:
        deadline = monotonic() + (auth.as_utc(claim["lease_until"]) - auth.utc_now()).total_seconds() - 2
        background = render_fake(request, active, deadline)
    else:
        background = _render_container(bind, claim, request, container)
    return compose_creative(snapshot, claim["locale"], claim["ratio"], None, background=background)


def raw_photo(frame):
    # Preserve the post-checker RGB frame exactly, without layout, tint or branding.
    image = Image.frombytes("RGB", frame.size, frame.pixels)
    if image.size != (512, 512) or image.convert("L").entropy() < 3:
        raise InvalidImage
    output = BytesIO()
    image.save(output, "PNG")
    with Image.open(BytesIO(output.getvalue()), formats=["PNG"]) as decoded:
        if decoded.tobytes() != frame.pixels:
            raise InvalidImage
    return output.getvalue()


def process_one(bind, store: AssetStore, render=run_image, checkpoint=lambda _stage: None, *,
                video_provider: VideoProvider | None = None, container=None):
    claim = _claim(bind, container)
    if claim is None:
        return False
    object_id = None
    try:
        checkpoint("claimed")
        prepared = _prepare(bind, claim, container)
        if prepared is None:
            return False
        object_id, snapshot, source = prepared
        media = store.read(source["id"], source["digest"], source["size"]) if source else None
        checkpoint("before_render")
        duration = claim["duration_seconds"]
        metadata = {"mime_type": "image/png"}
        if source and source["brand_photo"]:
            from app.creative_background import BackgroundFrame
            with Image.open(BytesIO(media), formats=["PNG"]) as image:
                if image.size != (512, 512) or image.mode != "RGB":
                    raise InvalidImage
                frame = BackgroundFrame(image.tobytes())
            branded = compose_creative(snapshot, claim["locale"], "1:1", None, background=frame)
            canonical, width, height = normalize(branded, "image/png")
        elif duration is None:
            raw = (_render_local_image(bind, claim, snapshot, container) if claim["local_image_profile_digest"]
                   else render(snapshot, claim["locale"], claim["ratio"], media))
            canonical, width, height = normalize(raw, "image/png")
        else:
            template = {**snapshot, "video_template": True}
            next_theme = "amber" if snapshot["theme"] == "blue" else "blue"
            opening = render(template, claim["locale"], claim["ratio"], None)
            closing = render({**template, "theme": next_theme}, claim["locale"], claim["ratio"], media)
            provider = video_provider or TemplateVideoProvider(DockerSandbox())
            output = provider.render((opening, closing), claim["ratio"], duration, claim["id"])
            canonical, width, height = output.data, output.width, output.height
            metadata = {"mime_type": "video/mp4", "duration_ms": output.duration_ms, "fps": output.fps, "codec": output.codec}
        checkpoint("before_store")
        digest, size = store.put(object_id, canonical)
        checkpoint("promoted")
        with Session(bind) as db, db.begin():
            guard(db)
            if claim["local_image_profile_digest"] and claim["local_image_profile_digest"] != _available_image_profile(db, container):
                raise LocalImageUnavailable
            _authorize_worker(db, claim)
            if container is not None and claim["local_image_profile_digest"]:
                attempt = _container_attempt(db, claim, lock=True)
                if (attempt is None or attempt["phase"] != "stopped" or attempt["container_id"] is None
                        or clock(db) >= auth.as_utc(attempt["deadline"])):
                    raise LocalImageUncertain
            if duration is not None or source:
                _job_source(db, claim)
                auth.recheck_locked_session(db, claim["actor_id"], claim["session_id"])
            now = clock(db)
            scope = {"business_id": claim["business_id"], "campaign_id": claim["campaign_id"]}
            changed = db.execute(objects.update().where(
                objects.c.id == object_id, objects.c.state == "staged",
            ).values(state="sealed", digest=digest, size=size))
            if changed.rowcount != 1:
                raise HTTPException(409, "Creative object is no longer active")
            asset_id = uuid4()
            db.execute(assets.insert().values(
                **scope, **metadata, id=asset_id, object_id=object_id, kind="generated",
                width=width, height=height, created_at=now,
            ))
            db.execute(variants.insert().values(**scope, id=uuid4(), job_id=claim["id"], asset_id=asset_id, created_at=now))
            end(db, claim["id"], "completed", now)
            db.execute(reservations.update().where(reservations.c.job_id == claim["id"]).values(released_at=now))
            checkpoint("before_commit")
    except (auth.InvalidSession, BusinessNotFound, PermissionDenied):
        _dispose(bind, claim, object_id, "canceled", error="access_ended")
    except ArabicCopyRequired:
        _dispose(bind, claim, object_id, "failed", error="arabic_copy_required")
    except VideoExecutionUncertain:
        _dispose(bind, claim, object_id, "ambiguous", error="sandbox_unconfirmed")
    except LocalImageCanceled:
        _dispose(bind, claim, object_id, "canceled", error="local_image_canceled")
    except LocalImageFailed as error:
        _dispose(bind, claim, object_id, "failed", error="local_image_timeout" if error.timed_out else "local_image_failed")
    except LocalImageUnavailable:
        _dispose(bind, claim, object_id, "failed", error="local_image_unavailable")
    except LocalImageUncertain:
        _dispose(bind, claim, object_id, "ambiguous", error="local_image_unconfirmed")
    except (HTTPException, InvalidImage, InvalidVideo, StorageError, OSError, subprocess.SubprocessError):
        _dispose(bind, claim, object_id, "failed", error="render_failed")
    return True


def retire_campaign(db, tenant, campaign_id):
    # The caller holds the campaign lock. Metadata survives the campaign cascade.
    db.execute(select(jobs.c.id).where(*scoped(jobs, tenant.business_id, campaign_id))
               .order_by(jobs.c.id).with_for_update()).close()
    now = clock(db)
    db.execute(objects.update().where(
        *scoped(objects, tenant.business_id, campaign_id), objects.c.state.in_(("staged", "sealed", "unverified")),
    ).values(state="delete_pending", delete_after=now))


def cleanup_one(bind, store: AssetStore):
    with Session(bind) as db, db.begin():
        guard(db)
        open_slot = select(reservations.c.id).where(
            reservations.c.business_id == objects.c.business_id, reservations.c.campaign_id == objects.c.campaign_id,
            reservations.c.slot_at.is_not(None), reservations.c.released_at.is_(None),
        ).exists()
        # Unfinished uploads are written only while holding their object row lock.
        # Staging for a creative job remains protected while any live slot owns it.
        expired_stage = (objects.c.state == "staged") & (objects.c.created_at < clock(db) - timedelta(hours=1))
        item = db.execute(select(objects.c.id).where(
            ((objects.c.state == "delete_pending") & (objects.c.delete_after <= clock(db)) | expired_stage), ~open_slot,
        ).order_by(objects.c.delete_after).limit(1).with_for_update(skip_locked=True)).scalar_one_or_none()
        if item is None:
            return False
        store.delete(item)
        db.execute(objects.update().where(objects.c.id == item).values(state="deleted"))
        return True
