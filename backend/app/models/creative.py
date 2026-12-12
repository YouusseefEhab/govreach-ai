"""Creative catalog. Object and quota records survive campaign deletion."""

import sqlalchemy as sa

from app.core.database import Base


def scope(*, campaign_fk=True):
    return [
        sa.Column("business_id", sa.Uuid(), nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=False),
        *([sa.ForeignKeyConstraint(
            ["business_id", "campaign_id"], ["campaigns.business_id", "campaigns.id"], ondelete="CASCADE",
        )] if campaign_fk else []),
    ]


def scoped_fk(column, parent):
    return sa.ForeignKeyConstraint(
        ["business_id", "campaign_id", column], [f"{parent}.business_id", f"{parent}.campaign_id", f"{parent}.id"],
        deferrable=True, initially="DEFERRED",
    )


def table(name, *fields):
    return sa.Table(name, Base.metadata, sa.Column("id", sa.Uuid(), primary_key=True), *fields)


def scoped_identity(name):
    return sa.UniqueConstraint("business_id", "campaign_id", "id", name=f"uq_{name}_scope")


def timestamp(name, *, nullable=False):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


plans = table(
    "creative_plans", *scope(), scoped_identity("creative_plans"),
    sa.Column("revision", sa.Integer(), nullable=False),
    sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("snapshot", sa.JSON(), nullable=False), timestamp("created_at"),
    sa.UniqueConstraint("business_id", "campaign_id", "revision", name="uq_creative_plan_revision"),
    sa.CheckConstraint("revision > 0 AND length(CAST(snapshot AS TEXT)) <= 8192", name="ck_creative_plan_bounds"),
)

objects = table(
    "creative_objects", *scope(campaign_fk=False), scoped_identity("creative_objects"),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("job_id", sa.Uuid(), index=True),
    sa.Column("digest", sa.String(64)), sa.Column("size", sa.Integer()),
    timestamp("created_at"), timestamp("delete_after", nullable=True),
    sa.CheckConstraint("state IN ('staged','sealed','unverified','delete_pending','deleted')", name="ck_creative_object_state"),
    sa.CheckConstraint(
        "(digest IS NULL AND size IS NULL AND state <> 'sealed') OR "
        "(digest IS NOT NULL AND length(digest) = 64 AND size IS NOT NULL AND size BETWEEN 1 AND 10485760)",
        name="ck_creative_object_integrity",
    ),
    sa.Index("ix_creative_object_cleanup", "state", "delete_after"),
)

assets = table(
    "creative_assets", *scope(), scoped_identity("creative_assets"),
    sa.Column("object_id", sa.Uuid(), nullable=False, unique=True),
    sa.Column("kind", sa.String(10), nullable=False),
    sa.Column("mime_type", sa.String(20), nullable=False),
    sa.Column("width", sa.Integer(), nullable=False), sa.Column("height", sa.Integer(), nullable=False),
    sa.Column("duration_ms", sa.Integer()), sa.Column("fps", sa.SmallInteger()), sa.Column("codec", sa.String(8)),
    timestamp("created_at"), timestamp("deleted_at", nullable=True),
    scoped_fk("object_id", "creative_objects"),
    sa.CheckConstraint(
        "(kind IN ('upload','generated') AND mime_type = 'image/png' AND duration_ms IS NULL AND fps IS NULL AND codec IS NULL) "
        "OR (kind = 'generated' AND mime_type = 'video/mp4' AND duration_ms IS NOT NULL AND duration_ms BETWEEN 6000 AND 15000 "
        "AND fps IS NOT NULL AND fps BETWEEN 1 AND 30 AND codec IS NOT NULL AND codec = 'h264' "
        "AND width <= 720 AND height <= 720 AND width % 2 = 0 AND height % 2 = 0)",
        name="ck_creative_asset_type",
    ),
    sa.CheckConstraint(
        "width BETWEEN 1 AND 4096 AND height BETWEEN 1 AND 4096 AND width * height <= 12000000",
        name="ck_creative_asset_dimensions",
    ),
    sa.Index("ix_creative_asset_history", "business_id", "campaign_id", "created_at", "id"),
)

jobs = table(
    "creative_jobs", *scope(), scoped_identity("creative_jobs"),
    sa.Column("plan_id", sa.Uuid(), nullable=False),
    sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("session_id", sa.Uuid(), sa.ForeignKey("auth_sessions.id", ondelete="SET NULL")),
    sa.Column("idempotency_key", sa.Uuid(), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("locale", sa.String(5), nullable=False), sa.Column("ratio", sa.String(4), nullable=False),
    sa.Column("duration_seconds", sa.SmallInteger()),
    sa.Column("state", sa.String(12), nullable=False),
    sa.Column("attempt", sa.SmallInteger(), nullable=False, server_default="0"),
    sa.Column("fence", sa.Uuid()), timestamp("lease_until", nullable=True),
    timestamp("created_at"), timestamp("finished_at", nullable=True), timestamp("cancel_at", nullable=True),
    sa.Column("error_code", sa.String(24)), sa.Column("retry_of", sa.Uuid()),
    scoped_fk("plan_id", "creative_plans"), scoped_fk("retry_of", "creative_jobs"),
    sa.UniqueConstraint("business_id", "actor_id", "idempotency_key", name="uq_creative_job_idempotency"),
    sa.CheckConstraint("locale IN ('en','ar-EG') AND ratio IN ('1:1','9:16','16:9')", name="ck_creative_job_options"),
    sa.CheckConstraint("duration_seconds IS NULL OR duration_seconds BETWEEN 6 AND 15", name="ck_creative_job_duration"),
    sa.CheckConstraint(
        "state IN ('queued','running','completed','failed','canceled','ambiguous') AND attempt BETWEEN 0 AND 1 AND "
        "((state = 'running' AND fence IS NOT NULL AND lease_until IS NOT NULL) OR "
        "(state <> 'running' AND fence IS NULL AND lease_until IS NULL)) AND "
        "((state IN ('queued','running')) = (finished_at IS NULL))", name="ck_creative_job_state",
    ),
    sa.Index("ix_creative_job_claim", "state", "created_at", "id"),
    sa.Index("ix_creative_job_lease", "state", "lease_until"),
)

job_inputs = sa.Table(
    "creative_job_inputs", Base.metadata, *scope(),
    sa.Column("job_id", sa.Uuid(), primary_key=True),
    sa.Column("asset_id", sa.Uuid(), nullable=False),
    sa.Column("asset_digest", sa.String(64)),
    sa.CheckConstraint("asset_digest IS NULL OR length(asset_digest) = 64", name="ck_creative_input_digest"),
    scoped_fk("job_id", "creative_jobs"), scoped_fk("asset_id", "creative_assets"),
    sa.Index("ix_creative_job_input_asset", "asset_id"),
)

variants = table(
    "creative_variants", *scope(), scoped_identity("creative_variants"),
    sa.Column("job_id", sa.Uuid(), nullable=False, unique=True), sa.Column("asset_id", sa.Uuid(), nullable=False, unique=True),
    sa.Column("review_status", sa.String(8), nullable=False, server_default="draft"),
    sa.Column("review_version", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("reviewed_by", sa.Uuid(), sa.ForeignKey("users.id")), timestamp("reviewed_at", nullable=True),
    timestamp("created_at"), scoped_fk("job_id", "creative_jobs"), scoped_fk("asset_id", "creative_assets"),
    sa.CheckConstraint(
        "review_status IN ('draft','approved','rejected') AND review_version >= 0 AND "
        "((review_status = 'draft' AND reviewed_by IS NULL AND reviewed_at IS NULL) OR "
        "(review_status <> 'draft' AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))",
        name="ck_creative_review",
    ),
    sa.Index("ix_creative_variant_history", "business_id", "campaign_id", "created_at", "id"),
)

reviews = table(
    "creative_review_events", *scope(), scoped_identity("creative_review_events"),
    sa.Column("variant_id", sa.Uuid(), nullable=False),
    sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
    sa.Column("version", sa.Integer(), nullable=False),
    sa.Column("decision", sa.String(18), nullable=False),
    sa.Column("reason", sa.String(500)),
    sa.Column("historical", sa.Boolean(), nullable=False, server_default=sa.false()),
    timestamp("created_at"), scoped_fk("variant_id", "creative_variants"),
    sa.UniqueConstraint("variant_id", "version", name="uq_creative_review_event_version"),
    sa.CheckConstraint(
        "version >= 0 AND ((decision = 'changes_requested' AND reason IS NOT NULL AND length(reason) BETWEEN 1 AND 500)"
        " OR (decision IN ('approved','rejected') AND reason IS NULL))",
        name="ck_creative_review_event",
    ),
)

revision_links = sa.Table(
    "creative_revision_links", Base.metadata, *scope(),
    sa.Column("job_id", sa.Uuid(), primary_key=True),
    sa.Column("review_id", sa.Uuid(), nullable=False),
    scoped_fk("job_id", "creative_jobs"), scoped_fk("review_id", "creative_review_events"),
    sa.Index("ix_creative_revision_review", "review_id"),
)

quota = sa.Table(
    "creative_quota_state", Base.metadata, sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
    sa.Column("policy_digest", sa.String(64)),
    sa.Column("video_policy_digest", sa.String(64)),
    sa.CheckConstraint("id = 1", name="ck_creative_quota_singleton"),
)

ACTIVE_LOCAL_IMAGE_SLOT = sa.text("local_image_profile_digest IS NOT NULL AND slot_at IS NOT NULL AND released_at IS NULL")

reservations = table(
    "creative_reservations", *scope(campaign_fk=False),
    sa.Column("job_id", sa.Uuid(), nullable=False, unique=True), sa.Column("actor_id", sa.Uuid(), nullable=False),
    sa.Column("utc_day", sa.Date(), nullable=False),
    sa.Column("work_units", sa.Integer(), nullable=False, server_default="1"),
    sa.Column("local_image_profile_digest", sa.String(64), sa.CheckConstraint(
        "local_image_profile_digest IS NULL OR (length(local_image_profile_digest) = 64 AND work_units = 1)",
        name="ck_creative_local_image_profile",
    )),
    timestamp("slot_at", nullable=True), timestamp("released_at", nullable=True),
    sa.CheckConstraint(
        "(work_units = 1 OR work_units BETWEEN 6 AND 15) "
        "AND (released_at IS NULL OR (slot_at IS NOT NULL AND released_at >= slot_at))",
        name="ck_creative_reservation",
    ),
    sa.Index("ix_creative_reservation_day", "utc_day", "business_id", "actor_id"),
    sa.Index("ix_creative_reservation_slot", "released_at", "slot_at"),
    sa.Index("uq_creative_local_image_slot", "work_units", unique=True,
             postgresql_where=ACTIVE_LOCAL_IMAGE_SLOT, sqlite_where=ACTIVE_LOCAL_IMAGE_SLOT),
)

# The reservation and its evidence outlive campaign deletion. A job may not be
# retried in place, so a reservation can own at most one container attempt.
container_attempts = sa.Table(
    "creative_container_attempts", Base.metadata,
    sa.Column("reservation_id", sa.Uuid(), sa.ForeignKey("creative_reservations.id"), primary_key=True),
    sa.Column("fence", sa.Uuid(), nullable=False),
    sa.Column("nonce", sa.Uuid(), nullable=False, unique=True),
    sa.Column("phase", sa.String(10), nullable=False),
    timestamp("deadline"),
    sa.Column("daemon_id", sa.String(128)),
    sa.Column("container_id", sa.String(64), unique=True),
    sa.CheckConstraint(
        "(phase = 'reserved' AND daemon_id IS NULL AND container_id IS NULL) OR "
        "(phase = 'creating' AND daemon_id IS NOT NULL AND container_id IS NULL) OR "
        "(phase IN ('created','running','stopping') AND daemon_id IS NOT NULL AND container_id IS NOT NULL) OR "
        "(phase = 'stopped' AND ((daemon_id IS NULL AND container_id IS NULL) OR "
        "(daemon_id IS NOT NULL AND container_id IS NOT NULL)))",
        name="ck_creative_container_phase",
    ),
    sa.CheckConstraint("container_id IS NULL OR length(container_id) = 64", name="ck_creative_container_id"),
)
