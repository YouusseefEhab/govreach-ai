"""Opt-in, synthetic-only creative workflow."""

from datetime import datetime
import re
from typing import Annotated, Literal
from unicodedata import category
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.api.dependencies.auth import CurrentSession, DatabaseSession
from app.api.dependencies.tenant import TENANT_ERRORS, EditableCampaign, PrivateRoute, ReadableCampaign, ReadTenant, WriteTenant
from app.core.config import settings
from app.creative_media import ARABIC_DESCRIPTION_MAX, ARABIC_HEADLINE_MAX, InvalidImage, arabic_copy_available, synthetic_upload
from app.creative_storage import MAX_BYTES, LocalAssetStore, StorageError
from app.models.creative import assets, job_inputs, jobs, objects, plans, reviews, revision_links, variants
from app.providers.text import GenerationError
from app.repositories.campaign import get_campaign_for_update
from app.services import auth, creative, creative_review, security_audit
from app.services.provider_input import validate_provider_inputs
from app.services.tenant import get_tenant, require_role


def demo(db: DatabaseSession):
    if not settings.creative_demo_enabled or settings.app_env != "development" or settings.auth_registration_enabled:
        raise HTTPException(404, "Creative demo is unavailable")
    try:
        creative.guard(db)
    except RuntimeError:
        raise HTTPException(503, "Creative demo is unavailable") from None


def get_store():
    if settings.creative_storage_root is None:
        raise HTTPException(503, "Creative storage unavailable")
    try:
        return LocalAssetStore(settings.creative_storage_root)
    except StorageError:
        raise HTTPException(503, "Creative storage unavailable") from None


router = APIRouter(tags=["Creative demo"], route_class=PrivateRoute, dependencies=[Depends(demo)], responses=TENANT_ERRORS)
campaign_url = "/campaigns/{campaign_id}"
asset_url = "/businesses/{business_id}/creative-assets/{asset_id}"
Store = Annotated[LocalAssetStore, Depends(get_store)]
Idempotency = Annotated[UUID, Header(alias="Idempotency-Key")]
Limit = Annotated[int, Query(ge=1, le=100)]


class CreativeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ArabicCopy(CreativeRequest):
    headline: str = Field(min_length=1, max_length=ARABIC_HEADLINE_MAX)
    description: str = Field(min_length=1, max_length=ARABIC_DESCRIPTION_MAX)


class EnglishVideoCopy(ArabicCopy):
    """English storyboard text that the owner has reviewed."""


class PlanCreate(CreativeRequest):
    theme: Literal["blue", "amber"] = "blue"
    arabic_copy: ArabicCopy | None = None
    english_video_copy: EnglishVideoCopy | None = None


class ImageJobCreate(CreativeRequest):
    plan_id: UUID
    locale: Literal["en", "ar-EG"]
    ratio: Literal["1:1", "9:16", "16:9"]
    input_asset_id: UUID | None = None
    duration_seconds: int | None = Field(default=None, ge=6, le=15, strict=True, description="Set to queue a synthetic video.")
    revision_request_id: UUID | None = None


class Review(CreativeRequest):
    decision: Literal["approved", "rejected", "changes_requested"]
    expected_version: int = Field(ge=0, le=2**31-2, strict=True)
    reason: str | None = Field(default=None, max_length=500)


class PlanRead(BaseModel):
    id: UUID
    revision: int
    theme: Literal["blue", "amber"]
    arabic_copy_source: Literal["approved", "editor"] | None
    video_enabled: bool
    simulated_image_enabled: bool
    english_video_copy_available: bool
    created_at: datetime


class JobRead(BaseModel):
    id: UUID
    simulated_image: bool
    plan_id: UUID
    locale: Literal["en", "ar-EG"]
    ratio: Literal["1:1", "9:16", "16:9"]
    duration_seconds: int | None
    state: Literal["queued", "running", "completed", "failed", "canceled", "ambiguous"]
    error_code: str | None
    created_at: datetime
    finished_at: datetime | None


class AssetRead(BaseModel):
    id: UUID
    kind: Literal["upload", "generated"]
    mime_type: Literal["image/png", "video/mp4"]
    width: int
    height: int
    duration_ms: int | None
    fps: int | None
    codec: Literal["h264"] | None
    video_reference: bool = False
    created_at: datetime


class ReviewRead(BaseModel):
    id: UUID
    job_id: UUID
    asset_id: UUID
    review_status: Literal["draft", "approved", "rejected"]
    review_version: int
    created_at: datetime


class VariantRead(ReviewRead):
    simulated_image: bool
    locale: Literal["en", "ar-EG"]
    ratio: Literal["1:1", "9:16", "16:9"]
    plan_id: UUID
    plan_revision: int
    duration_seconds: int | None
    duration_ms: int | None
    mime_type: Literal["image/png", "video/mp4"]
    width: int
    height: int
    media_available: bool
    revision_request_id: UUID | None
    source_variant_id: UUID | None


class SceneRead(BaseModel):
    number: int
    start_ms: int
    duration_ms: int
    theme: Literal["blue", "amber"]
    headline: str
    caption: str
    reference_asset_id: UUID | None
    reference_available: bool


class VariantDetail(VariantRead):
    headline: str | None
    caption: str | None
    theme: Literal["blue", "amber"]
    scenes: list[SceneRead]


class ComparisonRead(BaseModel):
    left: VariantDetail
    right: VariantDetail
    changes: list[str]


class ReviewEventRead(BaseModel):
    id: UUID
    variant_id: UUID
    actor_id: UUID
    version: int
    decision: Literal["approved", "rejected", "changes_requested"]
    reason: str | None
    historical: bool
    created_at: datetime


def job_read(db, row):
    keys = ("id", "plan_id", "locale", "ratio", "duration_seconds", "state", "error_code", "created_at", "finished_at")
    simulated = row.get("simulated_image")
    if simulated is None:
        simulated = db.scalar(select(creative_review.simulated_image()).select_from(jobs).where(
            *creative.scoped(jobs, row["business_id"], row["campaign_id"]), jobs.c.id == row["id"],
        ))
    return {**{key: row[key] for key in keys}, "simulated_image": bool(simulated)}


def plan_read(row):
    snapshot = row["snapshot"]
    return {
        "id": row["id"], "revision": row["revision"], "theme": snapshot["theme"], "created_at": row["created_at"],
        "arabic_copy_source": snapshot.get("arabic_copy_source") if arabic_copy_available(snapshot) else None,
        "video_enabled": settings.creative_video_enabled,
        "simulated_image_enabled": (settings.creative_image_backend == "local_fake"
                                    and row["business_id"] == settings.creative_local_image_business_id),
        "english_video_copy_available": "video_english_copy" in snapshot,
    }


def asset_read(row):
    keys = ("id", "kind", "mime_type", "width", "height", "duration_ms", "fps", "codec", "created_at")
    return {**{key: row[key] for key in keys}, "video_reference": row["kind"] == "upload" or row.get("approved_image", False)}


def variant_read(row):
    keys = ("id", "job_id", "asset_id", "review_status", "review_version", "created_at", "locale", "ratio")
    return {key: row[key] for key in keys if key in row}


def marketing(campaign):
    if campaign.campaign_type != "marketing":
        raise HTTPException(404, "Creative demo is unavailable")


def page(db, table, tenant, campaign, limit, skip):
    marketing(campaign)
    statement = select(table, creative_review.simulated_image()) if table is jobs else select(table)
    return db.execute(statement.where(*creative.scoped(table, tenant.business_id, campaign.id))
                      .order_by(table.c.created_at.desc(), table.c.id.desc()).offset(skip).limit(limit)).mappings()


@router.post(campaign_url + "/creative-plans", status_code=201, response_model=PlanRead)
def create_plan(campaign: EditableCampaign, tenant: WriteTenant, db: DatabaseSession, data: PlanCreate):
    marketing(campaign)
    return plan_read(creative.make_plan(db, tenant, campaign, data))


@router.get(campaign_url + "/creative-plans", response_model=list[PlanRead])
def list_plans(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, limit: Limit = 30,
               skip: Annotated[int, Query(ge=0, le=10000)] = 0):
    return [plan_read(row) for row in page(db, plans, tenant, campaign, limit, skip)]


@router.post(campaign_url + "/creative-jobs", status_code=202, response_model=JobRead)
def create_job(campaign: EditableCampaign, tenant: WriteTenant, db: DatabaseSession, data: ImageJobCreate, key: Idempotency):
    marketing(campaign)
    return job_read(db, creative.admit(db, tenant, campaign, data, key))


@router.get(campaign_url + "/creative-jobs", response_model=list[JobRead])
def list_jobs(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, limit: Limit = 30,
              skip: Annotated[int, Query(ge=0, le=10000)] = 0):
    return [job_read(db, row) for row in page(db, jobs, tenant, campaign, limit, skip)]


@router.get(campaign_url + "/creative-jobs/{job_id}", response_model=JobRead)
def get_job(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, job_id: UUID):
    marketing(campaign)
    return job_read(db, creative.row(db, jobs, tenant.business_id, campaign.id, job_id))


@router.post(campaign_url + "/creative-jobs/{job_id}/cancel", response_model=JobRead)
def cancel_job(campaign: EditableCampaign, tenant: WriteTenant, db: DatabaseSession, job_id: UUID):
    marketing(campaign)
    record = creative.row(db, jobs, tenant.business_id, campaign.id, job_id, lock=True)
    auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
    if record["state"] in creative.TERMINAL or record["cancel_at"] is not None:
        return job_read(db, record)
    now = creative.clock(db)
    if record["state"] == "queued":
        creative.end(db, job_id, "canceled", now)
    db.execute(jobs.update().where(jobs.c.id == job_id).values(cancel_at=now))
    security_audit.append(db, "creative_job_canceled", actor=tenant.user_id, business=tenant.business_id)
    saved = creative.row(db, jobs, tenant.business_id, campaign.id, job_id)
    db.commit()
    return job_read(db, saved)


@router.post(campaign_url + "/creative-jobs/{job_id}/retry", status_code=202, response_model=JobRead)
def retry_job(campaign: EditableCampaign, tenant: WriteTenant, db: DatabaseSession, job_id: UUID, key: Idempotency):
    marketing(campaign)
    previous = creative.row(db, jobs, tenant.business_id, campaign.id, job_id, lock=True)
    if previous["state"] not in ("failed", "canceled"):
        raise HTTPException(409, "Creative job cannot be retried")
    source = db.scalar(select(job_inputs.c.asset_id).where(job_inputs.c.job_id == job_id))
    request_id = db.scalar(select(revision_links.c.review_id).where(
        *creative.scoped(revision_links, tenant.business_id, campaign.id), revision_links.c.job_id == job_id,
    ))
    data = ImageJobCreate(plan_id=previous["plan_id"], locale=previous["locale"], ratio=previous["ratio"],
                          input_asset_id=source, duration_seconds=previous["duration_seconds"], revision_request_id=request_id)
    return job_read(db, creative.admit(db, tenant, campaign, data, key, retry_of=job_id))


@router.post(campaign_url + "/creative-uploads", status_code=201, response_model=AssetRead, openapi_extra={
    "requestBody": {"required": True, "content": {
        mime: {"schema": {"type": "string", "format": "binary"}} for mime in ("image/png", "image/jpeg")
    }},
})
async def upload(campaign: EditableCampaign, tenant: WriteTenant, db: DatabaseSession, store: Store, request: Request):
    marketing(campaign)
    campaign_id = campaign.id
    db.rollback()  # No locks or transaction remain open while receiving the request body.
    mime = request.headers.get("content-type", "")
    if mime not in ("image/png", "image/jpeg"):
        raise HTTPException(415, "Only synthetic PNG and JPEG fixtures are supported")
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_BYTES - len(body):
            raise HTTPException(413, "Creative upload is too large")
        body.extend(chunk)
    try:
        canonical, width, height = synthetic_upload(bytes(body), mime)
    except InvalidImage:
        security_audit.record_denial(db, "creative_rejected", actor=tenant.user_id, business=tenant.business_id)
        raise HTTPException(422, "Use a supported synthetic demo fixture") from None
    checked = get_tenant(db, tenant.business_id, tenant.user_id, tenant.session_id, for_write=True)
    current = get_campaign_for_update(db, tenant.business_id, campaign_id)
    if current is None:
        raise HTTPException(404, "Creative resource not found")
    marketing(current)
    require_role(checked, "editor")
    creative.gate(db)
    creative._check_storage_capacity(db, tenant.business_id)
    auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
    object_id = uuid4()
    now = creative.clock(db)
    scope = {"business_id": tenant.business_id, "campaign_id": campaign_id}
    # Commit the staging record before writing even these small, allowlisted fixtures.
    db.execute(objects.insert().values(**scope, id=object_id, state="staged", created_at=now))
    db.commit()
    try:
        creative.guard(db)
        current_tenant = get_tenant(db, tenant.business_id, tenant.user_id, tenant.session_id, for_write=True)
        require_role(current_tenant, "editor")
        if get_campaign_for_update(db, tenant.business_id, campaign_id) is None:
            raise HTTPException(404, "Creative resource not found")
        stored = creative.row(db, objects, tenant.business_id, campaign_id, object_id, lock=True)
        auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
        if stored["state"] != "staged":
            raise HTTPException(409, "Creative upload is no longer active")
        # Exact allowlisted fixtures normalize to small files. Hold the row only during publication.
        digest, size = store.put(object_id, canonical)
        db.execute(objects.update().where(objects.c.id == object_id).values(state="sealed", digest=digest, size=size))
        result = db.execute(assets.insert().values(
            **scope, id=uuid4(), object_id=object_id, kind="upload", mime_type="image/png",
            width=width, height=height, created_at=now,
        ).returning(assets)).mappings().one()
        db.commit()
        return asset_read(result)
    except StorageError:
        raise HTTPException(503, "Creative storage unavailable") from None


@router.get(campaign_url + "/creative-assets", response_model=list[AssetRead])
def list_assets(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, limit: Limit = 30,
                skip: Annotated[int, Query(ge=0, le=10000)] = 0):
    marketing(campaign)
    approved = select(variants.c.id).where(
        variants.c.asset_id == assets.c.id, *creative.scoped(variants, tenant.business_id, campaign.id),
        variants.c.review_status == "approved",
    ).exists()
    found = db.execute(select(assets, ((assets.c.mime_type == "image/png") & approved).label("approved_image"))
                       .join(objects, objects.c.id == assets.c.object_id).where(
        *creative.scoped(assets, tenant.business_id, campaign.id), assets.c.deleted_at.is_(None),
        objects.c.state == "sealed",
    ).order_by(assets.c.created_at.desc(), assets.c.id.desc()).offset(skip).limit(limit)).mappings()
    return [asset_read(item) for item in found]


@router.get(campaign_url + "/creative-variants", response_model=list[VariantRead])
def list_variants(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, limit: Limit = 30,
                  skip: Annotated[int, Query(ge=0, le=10000)] = 0):
    marketing(campaign)
    found = db.execute(creative_review.catalog(tenant.business_id, campaign.id)
                       .order_by(variants.c.created_at.desc(), variants.c.id.desc()).offset(skip).limit(limit)).mappings()
    return [creative_review.summary(item) for item in found]


@router.get(campaign_url + "/creative-variants/{variant_id}", response_model=VariantDetail)
def inspect_variant(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, variant_id: UUID):
    marketing(campaign)
    record = db.execute(creative_review.catalog(tenant.business_id, campaign.id)
                        .where(variants.c.id == variant_id)).mappings().one_or_none()
    if record is None:
        raise HTTPException(404, "Creative version unavailable")
    return creative_review.detail(db, record)


@router.get(campaign_url + "/creative-compare", response_model=ComparisonRead)
def compare_variants(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, left: UUID, right: UUID):
    marketing(campaign)
    return creative_review.compare(db, (tenant.business_id, campaign.id), left, right)


@router.get(campaign_url + "/creative-variants/{variant_id}/history", response_model=list[ReviewEventRead])
def review_history(campaign: ReadableCampaign, tenant: ReadTenant, db: DatabaseSession, variant_id: UUID,
                   limit: Limit = 30, before_version: Annotated[int | None, Query(ge=0)] = None):
    marketing(campaign)
    creative.row(db, variants, tenant.business_id, campaign.id, variant_id)
    query = select(reviews).where(
        *creative.scoped(reviews, tenant.business_id, campaign.id), reviews.c.variant_id == variant_id,
    )
    if before_version is not None:
        query = query.where(reviews.c.version < before_version)
    return db.execute(query.order_by(reviews.c.version.desc()).limit(limit)).mappings().all()


def _review_reason(data):
    if data.decision != "changes_requested":
        if data.reason is not None:
            raise HTTPException(422, "Only a revision request accepts a reason")
        return None
    reason = (data.reason or "").strip()
    if not reason or any(category(char) in {"Cc", "Cf", "Cs"} and char not in "\n\t" for char in reason):
        raise HTTPException(422, "Enter a revision reason using plain text")
    try:
        validate_provider_inputs({"reason": reason})
    except GenerationError:
        raise HTTPException(422, "Remove credential-like text from the revision reason") from None
    return reason


@router.patch(campaign_url + "/creative-variants/{variant_id}/review", response_model=ReviewRead)
def review_variant(campaign: EditableCampaign, tenant: WriteTenant, db: DatabaseSession, variant_id: UUID, data: Review, store: Store):
    marketing(campaign)
    require_role(tenant, "owner")
    record = creative.row(db, variants, tenant.business_id, campaign.id, variant_id, lock=True)
    if record["review_version"] != data.expected_version:
        raise HTTPException(409, "Creative review changed")
    reason = _review_reason(data)
    decision = data.decision
    values = {"review_version": record["review_version"] + 1}
    if decision != "changes_requested":
        if record["review_status"] in {"approved", decision}:
            raise HTTPException(409, "This creative decision cannot change")
        asset = creative.row(db, assets, tenant.business_id, campaign.id, record["asset_id"])
        stored = creative.row(db, objects, tenant.business_id, campaign.id, asset["object_id"])
        if asset["deleted_at"] is not None or stored["state"] != "sealed":
            raise HTTPException(409, "Creative asset unavailable")
        try:
            store.read(stored["id"], stored["digest"], stored["size"])
        except StorageError:
            raise HTTPException(409, "Creative asset unavailable") from None
    auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
    now = creative.clock(db)
    if decision != "changes_requested":
        values.update(review_status=decision, reviewed_by=tenant.user_id, reviewed_at=now)
    result = db.execute(variants.update().where(
        *creative.scoped(variants, tenant.business_id, campaign.id),
        variants.c.id == variant_id, variants.c.review_version == data.expected_version,
    ).values(**values).returning(variants)).mappings().one_or_none()
    if result is None:
        raise HTTPException(409, "Creative review changed")
    db.execute(reviews.insert().values(
        id=uuid4(), business_id=tenant.business_id, campaign_id=campaign.id, variant_id=variant_id,
        actor_id=tenant.user_id, version=values["review_version"], decision=decision, reason=reason, created_at=now,
    ))
    security_audit.append(db, "creative_" + decision, actor=tenant.user_id, business=tenant.business_id)
    db.commit()
    return variant_read(result)


@router.delete(campaign_url + "/creative-assets/{asset_id}", status_code=204)
def delete_asset(campaign: EditableCampaign, tenant: WriteTenant, db: DatabaseSession, asset_id: UUID):
    marketing(campaign)
    require_role(tenant, "owner")
    asset = creative.row(db, assets, tenant.business_id, campaign.id, asset_id, lock=True)
    if (db.scalar(select(variants.c.id).where(variants.c.asset_id == asset_id).limit(1))
            or db.scalar(select(job_inputs.c.job_id).where(job_inputs.c.asset_id == asset_id).limit(1))):
        raise HTTPException(409, "Creative asset is referenced")
    auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)
    if asset["deleted_at"] is None:
        now = creative.clock(db)
        db.execute(assets.update().where(assets.c.id == asset_id).values(deleted_at=now))
        db.execute(objects.update().where(objects.c.id == asset["object_id"]).values(state="delete_pending", delete_after=now))
        security_audit.append(db, "creative_asset_deleted", actor=tenant.user_id, business=tenant.business_id)
        db.commit()
    return Response(status_code=204)


def _byte_range(values, size):
    if len(values) != 1:
        return None
    match = re.fullmatch(r"bytes=([0-9]{0,10})-([0-9]{0,10})", values[0])
    if match is None or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:
        return (max(0, size - int(last)), size - 1) if int(last) else None
    start, end = int(first), min(int(last), size - 1) if last else size - 1
    return (start, end) if start <= end else None


def media(business_id, asset_id, session, db, store, request, *, head=False, download=False):
    user_id = session.user.id
    get_tenant(db, business_id, user_id, session.session_id)
    lookup = select(objects.c.id, objects.c.digest, objects.c.size, assets.c.mime_type).join(
        assets, (assets.c.object_id == objects.c.id) & (assets.c.business_id == objects.c.business_id)
        & (assets.c.campaign_id == objects.c.campaign_id),
    ).where(assets.c.id == asset_id, assets.c.business_id == business_id, assets.c.deleted_at.is_(None),
            objects.c.state == "sealed")
    record = db.execute(lookup).one_or_none()
    db.rollback()
    if record is None:
        raise HTTPException(404, "Creative asset unavailable")
    try:
        data = store.read(record.id, record.digest, record.size)
    except StorageError:
        raise HTTPException(404, "Creative asset unavailable") from None
    headers = {"Content-Length": str(record.size), "X-Content-Type-Options": "nosniff",
               "Cross-Origin-Resource-Policy": "same-origin", "Cache-Control": "no-store"}
    if download:
        suffix = "mp4" if record.mime_type == "video/mp4" else "png"
        headers["Content-Disposition"] = f'attachment; filename="marketpilot-demo.{suffix}"'
    if record.mime_type == "video/mp4":
        # Revalidate after disk I/O and before returning any bytes, including Range responses.
        get_tenant(db, business_id, user_id, session.session_id, for_write=True)
        if db.execute(lookup).one_or_none() != record:
            raise HTTPException(404, "Creative asset unavailable")
        auth.recheck_locked_session(db, user_id, session.session_id)
        db.rollback()
        headers["Accept-Ranges"] = "bytes"
        requested = request.headers.getlist("range")
        if not head and requested and "if-range" not in request.headers:
            bounds = _byte_range(requested, record.size)
            if bounds is None:
                return Response(status_code=416, headers={**headers, "Content-Length": "0", "Content-Range": f"bytes */{record.size}"})
            first, last = bounds
            headers.update({"Content-Range": f"bytes {first}-{last}/{record.size}", "Content-Length": str(last-first+1)})
            return Response(data[first:last+1], status_code=206, media_type=record.mime_type, headers=headers)
    return Response(b"" if head else data, media_type=record.mime_type, headers=headers)


MEDIA_CONTENT = {"image/png": {}, "video/mp4": {}}


@router.get(asset_url + "/media", response_class=Response, responses={
    200: {"content": MEDIA_CONTENT}, 206: {"content": {"video/mp4": {}}}, 416: {"description": "Unsupported byte range"},
})
def preview_asset(business_id: UUID, asset_id: UUID, session: CurrentSession, db: DatabaseSession, store: Store, request: Request):
    return media(business_id, asset_id, session, db, store, request)


@router.head(asset_url + "/media", response_class=Response)
def head_asset(business_id: UUID, asset_id: UUID, session: CurrentSession, db: DatabaseSession, store: Store, request: Request):
    return media(business_id, asset_id, session, db, store, request, head=True)


@router.get(asset_url + "/download", response_class=Response, responses={
    200: {"content": MEDIA_CONTENT}, 206: {"content": {"video/mp4": {}}}, 416: {"description": "Unsupported byte range"},
})
def download_asset(business_id: UUID, asset_id: UUID, session: CurrentSession, db: DatabaseSession, store: Store, request: Request):
    return media(business_id, asset_id, session, db, store, request, download=True)
