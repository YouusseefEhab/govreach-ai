"""Read-only projections over the frozen creative plan and sealed media catalog."""

from fastapi import HTTPException
from sqlalchemy import and_, select

from app.core.config import settings
from app.creative_local_image import profile_digest
from app.models.creative import assets, job_inputs, jobs, objects, plans, reservations, reviews, revision_links, variants
from app.services.creative import scoped


def same_scope(left, right):
    return and_(left.c.business_id == right.c.business_id, left.c.campaign_id == right.c.campaign_id)


def simulation_profile():
    """Business eligible for new simulations and the digest identifying saved simulations."""
    business = settings.creative_local_image_business_id if settings.creative_image_backend == "local_fake" else None
    return business, profile_digest()


def simulated_image():
    # Historical provenance comes from the frozen admission, never today's demo settings.
    return select(reservations.c.id).where(
        reservations.c.job_id == jobs.c.id, same_scope(reservations, jobs),
        reservations.c.local_image_profile_digest == simulation_profile()[1],
    ).exists().label("simulated_image")


def catalog(business_id, campaign_id):
    return (
        select(
            variants, jobs.c.locale, jobs.c.ratio, jobs.c.plan_id, jobs.c.duration_seconds,
            plans.c.revision.label("plan_revision"), plans.c.snapshot,
            assets.c.mime_type, assets.c.duration_ms, assets.c.width, assets.c.height,
            ((assets.c.deleted_at.is_(None)) & (objects.c.state == "sealed")).label("media_available"),
            objects.c.digest, revision_links.c.review_id.label("revision_request_id"),
            reviews.c.variant_id.label("source_variant_id"), simulated_image(),
        )
        .join(jobs, and_(variants.c.job_id == jobs.c.id, same_scope(variants, jobs)))
        .join(plans, and_(jobs.c.plan_id == plans.c.id, same_scope(jobs, plans)))
        .join(assets, and_(variants.c.asset_id == assets.c.id, same_scope(variants, assets)))
        .join(objects, and_(assets.c.object_id == objects.c.id, same_scope(assets, objects)))
        .outerjoin(revision_links, and_(jobs.c.id == revision_links.c.job_id, same_scope(jobs, revision_links)))
        .outerjoin(reviews, and_(revision_links.c.review_id == reviews.c.id, same_scope(revision_links, reviews)))
        .where(*scoped(variants, business_id, campaign_id))
    )


SUMMARY_FIELDS = (
    "id", "job_id", "asset_id", "review_status", "review_version", "created_at", "locale", "ratio", "plan_id",
    "plan_revision", "duration_seconds", "duration_ms", "mime_type", "width", "height", "media_available",
    "revision_request_id", "source_variant_id", "simulated_image",
)


def summary(record):
    return {key: record[key] for key in SUMMARY_FIELDS}


def detail(db, record):
    snapshot = record["snapshot"]
    video = record["duration_seconds"] is not None
    if record["locale"] == "ar-EG":
        copy = snapshot.get("arabic_copy")
    elif video:
        copy = snapshot.get("video_english_copy")
    else:
        copy = {"headline": snapshot["business_name"], "description": snapshot["offer"]}
    result = {**summary(record), "headline": copy["headline"] if copy else None,
              "caption": copy["description"] if copy else None, "theme": snapshot["theme"], "scenes": []}
    if not video or not copy:
        return result

    reference = db.execute(
        select(assets.c.id, ((assets.c.deleted_at.is_(None)) & (objects.c.state == "sealed")
                             & (objects.c.digest == job_inputs.c.asset_digest)).label("available"))
        .select_from(job_inputs)
        .join(assets, and_(job_inputs.c.asset_id == assets.c.id, same_scope(job_inputs, assets)))
        .join(objects, and_(assets.c.object_id == objects.c.id, same_scope(assets, objects)))
        .where(*scoped(job_inputs, record["business_id"], record["campaign_id"]), job_inputs.c.job_id == record["job_id"])
    ).one_or_none()
    half_ms = record["duration_seconds"] * 500
    for number, theme in enumerate((snapshot["theme"], "amber" if snapshot["theme"] == "blue" else "blue"), start=1):
        scene_reference = reference if number == 2 else None
        result["scenes"].append({
            "number": number, "start_ms": (number - 1) * half_ms, "duration_ms": half_ms,
            "theme": theme, "headline": copy["headline"], "caption": copy["description"],
            "reference_asset_id": scene_reference.id if scene_reference else None,
            "reference_available": bool(scene_reference and scene_reference.available),
        })
    return result


def compare(db, scope, left, right):
    if left == right:
        raise HTTPException(422, "Select two different creative versions")
    found = {item["id"]: item for item in db.execute(catalog(*scope).where(variants.c.id.in_((left, right)))).mappings()}
    if len(found) != 2:
        raise HTTPException(404, "Creative version unavailable")
    first, second = found[left], found[right]
    if first["mime_type"] != second["mime_type"]:
        raise HTTPException(422, "Compare creative versions of the same format")
    a, b = detail(db, first), detail(db, second)
    fields = ("locale", "ratio", "plan_revision", "review_status", "duration_ms", "theme", "headline", "caption")
    changes = [field for field in fields if a[field] != b[field]]
    if [scene["reference_asset_id"] for scene in a["scenes"]] != [scene["reference_asset_id"] for scene in b["scenes"]]:
        changes.append("reference")
    if a["media_available"] and b["media_available"] and first["digest"] != second["digest"]:
        changes.append("rendered_media")
    return {"left": a, "right": b, "changes": changes}
