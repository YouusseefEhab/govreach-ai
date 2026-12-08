"""Tenant-scoped image admission, work leases, and recoverable storage publication."""

import base64
from datetime import timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.recovery_guard import require_released_database
from app.creative_media import InvalidImage, arabic_copy_available, normalize, validate_arabic_copy
from app.creative_storage import AssetStore, StorageError
from app.models.creative import assets, job_inputs, jobs, objects, plans, quota, reservations, variants
from app.providers.text import GenerationError
from app.repositories.campaign import get_campaign_for_update
from app.repositories.generated_content import recent_approved_arabic_contents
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


def gate(db) -> None:
    # Lock one row across independent worker and API connections. Bind a common policy
    # so conflicting deployments cannot silently multiply quotas.
    digest = sha256(settings.creative_limits.model_dump_json().encode()).hexdigest()
    result = db.execute(update(quota).where(quota.c.id == 1).values(
        policy_digest=func.coalesce(quota.c.policy_digest, digest),
    ).returning(quota.c.policy_digest)).scalar_one_or_none()
    if result != digest:
        raise HTTPException(503, "Creative quota unavailable")


def _check_counts(db, actor, business, *, day=None):
    limits = settings.creative_limits
    active = day is None
    condition = (reservations.c.slot_at.is_not(None) & reservations.c.released_at.is_(None)
                 if active else reservations.c.utc_day == day)
    counts = db.execute(select(
        func.count().filter(reservations.c.actor_id == actor),
        func.count().filter(reservations.c.business_id == business),
        func.count(),
    ).where(condition)).one()
    caps = ((limits.user_active, limits.business_active, limits.global_active) if active
            else (limits.user_daily, limits.business_daily, limits.global_daily))
    return any(count >= cap for count, cap in zip(counts, caps))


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
        for source in recent_approved_arabic_contents(db, tenant.business_id, campaign.id):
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


def admit(db, tenant, campaign, options, key, *, retry_of=None):
    plan = row(db, plans, tenant.business_id, campaign.id, options.plan_id)
    languages = {"both": {"en", "ar-EG"}, "arabic": {"ar-EG"}, "english": {"en"}}
    if options.locale not in languages.get(plan["snapshot"]["locale"], set()):
        raise HTTPException(422, "Creative locale is not enabled for this plan")
    fingerprint = sha256(json.dumps(
        [campaign.id, options.model_dump(mode="json"), str(retry_of) if retry_of else None], sort_keys=True,
    ).encode()).hexdigest()
    gate(db)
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
    if options.input_asset_id is not None:
        asset = row(db, assets, tenant.business_id, campaign.id, options.input_asset_id)
        if asset["deleted_at"] is not None or asset["kind"] != "upload":
            raise HTTPException(404, "Creative resource not found")
    now = clock(db)
    if _check_counts(db, tenant.user_id, tenant.business_id, day=now.date()):
        raise HTTPException(429, "Daily creative quota reached")
    ident = uuid4()
    saved = db.execute(jobs.insert().values(
        id=ident, business_id=tenant.business_id, campaign_id=campaign.id, plan_id=options.plan_id,
        actor_id=tenant.user_id, session_id=tenant.session_id, idempotency_key=key, request_hash=fingerprint,
        locale=options.locale, ratio=options.ratio, state="queued", created_at=now, retry_of=retry_of,
    ).returning(jobs)).mappings().one()
    if options.input_asset_id:
        db.execute(job_inputs.insert().values(
            business_id=tenant.business_id, campaign_id=campaign.id, job_id=ident, asset_id=options.input_asset_id,
        ))
    db.execute(reservations.insert().values(
        id=uuid4(), business_id=tenant.business_id, campaign_id=campaign.id,
        job_id=ident, actor_id=tenant.user_id, utc_day=now.date(),
    ))
    security_audit.append(db, "creative_job_admitted", actor=tenant.user_id, business=tenant.business_id)
    db.commit()
    return saved


def end(db, ident, state, now, *, error=None):
    db.execute(jobs.update().where(jobs.c.id == ident).values(
        state=state, finished_at=now, error_code=error, fence=None, lease_until=None,
    ))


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


def _claim(bind):
    with Session(bind) as db, db.begin():
        guard(db)
        now = clock(db)
        # Treat any started execution as ambiguous until its process is known to have stopped.
        expired = db.execute(select(jobs.c.id, jobs.c.attempt).where(
            jobs.c.state == "running", jobs.c.lease_until <= now,
        ).limit(10).with_for_update(skip_locked=True)).all()
        for ident, attempt in expired:
            end(db, ident, "ambiguous" if attempt else "failed", now, error="worker_lost")
        job = db.execute(select(jobs).where(jobs.c.state == "queued").order_by(
            jobs.c.created_at, jobs.c.id,
        ).limit(1).with_for_update(skip_locked=True)).mappings().one_or_none()
        if job is None:
            return None
        fence = uuid4()
        db.execute(jobs.update().where(jobs.c.id == job["id"]).values(
            state="running", fence=fence, lease_until=now + timedelta(seconds=LEASE_SECONDS),
        ))
        return {**job, "fence": fence}


def _prepare(bind, claim):
    with Session(bind) as db, db.begin():
        guard(db)
        _authorize_worker(db, claim)
        scope = (claim["business_id"], claim["campaign_id"])
        plan = row(db, plans, *scope, claim["plan_id"])
        if claim["locale"] == "ar-EG" and not arabic_copy_available(plan["snapshot"]):
            raise ArabicCopyRequired
        gate(db)
        _authorize_worker(db, claim)
        if _check_counts(db, claim["actor_id"], claim["business_id"]):
            db.execute(jobs.update().where(jobs.c.id == claim["id"]).values(state="queued", fence=None, lease_until=None))
            return None
        _check_storage_capacity(db, claim["business_id"])
        source_id = db.scalar(select(job_inputs.c.asset_id).where(job_inputs.c.job_id == claim["id"]))
        source = None
        if source_id is not None:
            asset = row(db, assets, *scope, source_id)
            source = row(db, objects, *scope, asset["object_id"])
            if asset["deleted_at"] is not None or source["state"] != "sealed":
                raise HTTPException(409, "Creative input is no longer available")
        object_id = uuid4()
        now = clock(db)
        db.execute(objects.insert().values(
            id=object_id, business_id=scope[0], campaign_id=scope[1], state="staged", created_at=now, job_id=claim["id"],
        ))
        db.execute(reservations.update().where(reservations.c.job_id == claim["id"]).values(slot_at=now))
        db.execute(jobs.update().where(jobs.c.id == claim["id"]).values(attempt=1))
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
        if current is not None and current["fence"] == claim["fence"]:
            end(db, claim["id"], "canceled" if current["cancel_at"] is not None else state, now, error=error)
        if object_id:
            db.execute(objects.update().where(objects.c.id == object_id, objects.c.state == "staged").values(
                state="delete_pending", delete_after=now,
            ))
        # Called only after a confirmed local terminal result, never from lease expiry.
        db.execute(reservations.update().where(
            reservations.c.job_id == claim["id"], reservations.c.slot_at.is_not(None), reservations.c.released_at.is_(None),
        ).values(released_at=now))


def process_one(bind, store: AssetStore, render=run_image, checkpoint=lambda _stage: None):
    claim = _claim(bind)
    if claim is None:
        return False
    object_id = None
    try:
        checkpoint("claimed")
        prepared = _prepare(bind, claim)
        if prepared is None:
            return False
        object_id, snapshot, source = prepared
        media = store.read(source["id"], source["digest"], source["size"]) if source else None
        checkpoint("before_render")
        raw = render(snapshot, claim["locale"], claim["ratio"], media)
        canonical, width, height = normalize(raw, "image/png")
        checkpoint("before_store")
        digest, size = store.put(object_id, canonical)
        checkpoint("promoted")
        with Session(bind) as db, db.begin():
            guard(db)
            _authorize_worker(db, claim)
            now = clock(db)
            scope = {"business_id": claim["business_id"], "campaign_id": claim["campaign_id"]}
            changed = db.execute(objects.update().where(
                objects.c.id == object_id, objects.c.state == "staged",
            ).values(state="sealed", digest=digest, size=size))
            if changed.rowcount != 1:
                raise HTTPException(409, "Creative object is no longer active")
            asset_id = uuid4()
            db.execute(assets.insert().values(
                **scope, id=asset_id, object_id=object_id, kind="generated", mime_type="image/png",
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
    except (HTTPException, InvalidImage, StorageError, OSError, subprocess.SubprocessError):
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
