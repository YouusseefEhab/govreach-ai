"""Record attributed creative reviews and link revision jobs to owner requests."""

from alembic import op
import sqlalchemy as sa


revision = "4d3b0b857a12"
down_revision = "2ce1d2470fb9"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("security_audit_events") as audit:
        audit.drop_constraint("ck_security_audit_action", type_="check")
        audit.create_check_constraint(
            "ck_security_audit_action",
            "action IN ('login', 'logout', 'sessions_revoked', 'membership_created', 'membership_changed', "
            "'content_approved', 'content_rejected', 'content_returned_to_draft', 'verification_requested', "
            "'verification_confirmed', 'recovery_requested', 'recovery_confirmed', 'auth_rate_limit', 'generation_quota', "
            "'restore_invalidation', 'retention_changed', 'creative_plan_created', 'creative_job_admitted', "
            "'creative_job_canceled', 'creative_rejected', 'creative_approved', 'creative_asset_deleted', "
            "'creative_changes_requested')",
        )
    op.create_table(
        "creative_review_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("business_id", sa.Uuid(), nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=False),
        sa.Column("variant_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(18), nullable=False),
        sa.Column("reason", sa.String(500)),
        sa.Column("historical", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["business_id", "campaign_id"], ["campaigns.business_id", "campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["business_id", "campaign_id", "variant_id"],
            ["creative_variants.business_id", "creative_variants.campaign_id", "creative_variants.id"],
            deferrable=True, initially="DEFERRED",
        ),
        sa.UniqueConstraint("business_id", "campaign_id", "id", name="uq_creative_review_events_scope"),
        sa.UniqueConstraint("variant_id", "version", name="uq_creative_review_event_version"),
        sa.CheckConstraint(
            "version >= 0 AND ((decision = 'changes_requested' AND reason IS NOT NULL AND length(reason) BETWEEN 1 AND 500)"
            " OR (decision IN ('approved','rejected') AND reason IS NULL))",
            name="ck_creative_review_event",
        ),
    )
    # Only the last decision exists on pre-upgrade variants. Mark these events as historical.
    op.execute(sa.text("""
        INSERT INTO creative_review_events
            (id, business_id, campaign_id, variant_id, actor_id, version, decision, historical, created_at)
        SELECT id, business_id, campaign_id, id, reviewed_by, review_version, review_status, TRUE, reviewed_at
        FROM creative_variants WHERE review_status IN ('approved','rejected')
    """))
    op.create_table(
        "creative_revision_links",
        sa.Column("business_id", sa.Uuid(), nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Uuid(), primary_key=True),
        sa.Column("review_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["business_id", "campaign_id"], ["campaigns.business_id", "campaigns.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["business_id", "campaign_id", "job_id"],
            ["creative_jobs.business_id", "creative_jobs.campaign_id", "creative_jobs.id"],
            deferrable=True, initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["business_id", "campaign_id", "review_id"],
            ["creative_review_events.business_id", "creative_review_events.campaign_id", "creative_review_events.id"],
            deferrable=True, initially="DEFERRED",
        ),
    )
    op.create_index("ix_creative_revision_review", "creative_revision_links", ["review_id"])


def downgrade():
    raise RuntimeError("Creative data requires forward recovery. Review history is forward-only.")
