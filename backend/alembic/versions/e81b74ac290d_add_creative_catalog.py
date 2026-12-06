"""Add the synthetic creative catalog, durable queue, and work-unit ledger."""

from alembic import op
import sqlalchemy as sa


revision = "e81b74ac290d"
down_revision = "b7e4c92af016"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index('ux_campaigns_business_id', 'campaigns', ['business_id', 'id'], unique=True)
    op.create_table('creative_plans',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('business_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('revision', sa.Integer(), nullable=False),
    sa.Column('author_id', sa.Uuid(), nullable=False),
    sa.Column('snapshot', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint('revision > 0 AND length(CAST(snapshot AS TEXT)) <= 8192', name='ck_creative_plan_bounds'),
    sa.ForeignKeyConstraint(['author_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id'], ['campaigns.business_id', 'campaigns.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('business_id', 'campaign_id', 'id', name='uq_creative_plans_scope'),
    sa.UniqueConstraint('business_id', 'campaign_id', 'revision', name='uq_creative_plan_revision')
    )
    op.create_table('creative_objects',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('business_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('state', sa.String(length=16), nullable=False),
    sa.Column('job_id', sa.Uuid(), nullable=True),
    sa.Column('digest', sa.String(length=64), nullable=True),
    sa.Column('size', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('delete_after', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("(digest IS NULL AND size IS NULL AND state <> 'sealed') OR (digest IS NOT NULL AND length(digest) = 64 AND size IS NOT NULL AND size BETWEEN 1 AND 10485760)", name='ck_creative_object_integrity'),
    sa.CheckConstraint("state IN ('staged','sealed','unverified','delete_pending','deleted')", name='ck_creative_object_state'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('business_id', 'campaign_id', 'id', name='uq_creative_objects_scope')
    )
    op.create_index('ix_creative_object_cleanup', 'creative_objects', ['state', 'delete_after'], unique=False)
    op.create_index('ix_creative_objects_job_id', 'creative_objects', ['job_id'], unique=False)
    op.create_table('creative_assets',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('business_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('object_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('mime_type', sa.String(length=20), nullable=False),
    sa.Column('width', sa.Integer(), nullable=False),
    sa.Column('height', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("kind IN ('upload','generated') AND mime_type = 'image/png'", name='ck_creative_asset_type'),
    sa.CheckConstraint('width BETWEEN 1 AND 4096 AND height BETWEEN 1 AND 4096 AND width * height <= 12000000', name='ck_creative_asset_dimensions'),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id', 'object_id'], ['creative_objects.business_id', 'creative_objects.campaign_id', 'creative_objects.id'], initially='DEFERRED', deferrable=True),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id'], ['campaigns.business_id', 'campaigns.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('business_id', 'campaign_id', 'id', name='uq_creative_assets_scope'),
    sa.UniqueConstraint('object_id')
    )
    op.create_index('ix_creative_asset_history', 'creative_assets', ['business_id', 'campaign_id', 'created_at', 'id'], unique=False)
    op.create_table('creative_jobs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('business_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('plan_id', sa.Uuid(), nullable=False),
    sa.Column('actor_id', sa.Uuid(), nullable=False),
    sa.Column('session_id', sa.Uuid(), nullable=True),
    sa.Column('idempotency_key', sa.Uuid(), nullable=False),
    sa.Column('request_hash', sa.String(length=64), nullable=False),
    sa.Column('locale', sa.String(length=5), nullable=False),
    sa.Column('ratio', sa.String(length=4), nullable=False),
    sa.Column('state', sa.String(length=12), nullable=False),
    sa.Column('attempt', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('fence', sa.Uuid(), nullable=True),
    sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('cancel_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('error_code', sa.String(length=24), nullable=True),
    sa.Column('retry_of', sa.Uuid(), nullable=True),
    sa.CheckConstraint("locale IN ('en','ar-EG') AND ratio IN ('1:1','9:16','16:9')", name='ck_creative_job_options'),
    sa.CheckConstraint("state IN ('queued','running','completed','failed','canceled','ambiguous') AND attempt BETWEEN 0 AND 1 AND ((state = 'running' AND fence IS NOT NULL AND lease_until IS NOT NULL) OR (state <> 'running' AND fence IS NULL AND lease_until IS NULL)) AND ((state IN ('queued','running')) = (finished_at IS NULL))", name='ck_creative_job_state'),
    sa.ForeignKeyConstraint(['actor_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id', 'plan_id'], ['creative_plans.business_id', 'creative_plans.campaign_id', 'creative_plans.id'], initially='DEFERRED', deferrable=True),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id', 'retry_of'], ['creative_jobs.business_id', 'creative_jobs.campaign_id', 'creative_jobs.id'], initially='DEFERRED', deferrable=True),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id'], ['campaigns.business_id', 'campaigns.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['session_id'], ['auth_sessions.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('business_id', 'actor_id', 'idempotency_key', name='uq_creative_job_idempotency'),
    sa.UniqueConstraint('business_id', 'campaign_id', 'id', name='uq_creative_jobs_scope')
    )
    op.create_index('ix_creative_job_claim', 'creative_jobs', ['state', 'created_at', 'id'], unique=False)
    op.create_index('ix_creative_job_lease', 'creative_jobs', ['state', 'lease_until'], unique=False)
    op.create_table('creative_job_inputs',
    sa.Column('business_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('job_id', sa.Uuid(), nullable=False),
    sa.Column('asset_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id', 'asset_id'], ['creative_assets.business_id', 'creative_assets.campaign_id', 'creative_assets.id'], initially='DEFERRED', deferrable=True),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id', 'job_id'], ['creative_jobs.business_id', 'creative_jobs.campaign_id', 'creative_jobs.id'], initially='DEFERRED', deferrable=True),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id'], ['campaigns.business_id', 'campaigns.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('job_id')
    )
    op.create_index('ix_creative_job_input_asset', 'creative_job_inputs', ['asset_id'], unique=False)
    op.create_table('creative_variants',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('business_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('job_id', sa.Uuid(), nullable=False),
    sa.Column('asset_id', sa.Uuid(), nullable=False),
    sa.Column('review_status', sa.String(length=8), server_default='draft', nullable=False),
    sa.Column('review_version', sa.Integer(), server_default='0', nullable=False),
    sa.Column('reviewed_by', sa.Uuid(), nullable=True),
    sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("review_status IN ('draft','approved','rejected') AND review_version >= 0 AND ((review_status = 'draft' AND reviewed_by IS NULL AND reviewed_at IS NULL) OR (review_status <> 'draft' AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))", name='ck_creative_review'),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id', 'asset_id'], ['creative_assets.business_id', 'creative_assets.campaign_id', 'creative_assets.id'], initially='DEFERRED', deferrable=True),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id', 'job_id'], ['creative_jobs.business_id', 'creative_jobs.campaign_id', 'creative_jobs.id'], initially='DEFERRED', deferrable=True),
    sa.ForeignKeyConstraint(['business_id', 'campaign_id'], ['campaigns.business_id', 'campaigns.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['reviewed_by'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('asset_id'),
    sa.UniqueConstraint('business_id', 'campaign_id', 'id', name='uq_creative_variants_scope'),
    sa.UniqueConstraint('job_id')
    )
    op.create_index('ix_creative_variant_history', 'creative_variants', ['business_id', 'campaign_id', 'created_at', 'id'], unique=False)
    op.create_table('creative_quota_state',
    sa.Column('id', sa.SmallInteger(), autoincrement=False, nullable=False),
    sa.Column('policy_digest', sa.String(length=64), nullable=True),
    sa.CheckConstraint('id = 1', name='ck_creative_quota_singleton'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('creative_reservations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('business_id', sa.Uuid(), nullable=False),
    sa.Column('campaign_id', sa.Integer(), nullable=False),
    sa.Column('job_id', sa.Uuid(), nullable=False),
    sa.Column('actor_id', sa.Uuid(), nullable=False),
    sa.Column('utc_day', sa.Date(), nullable=False),
    sa.Column('work_units', sa.Integer(), server_default='1', nullable=False),
    sa.Column('slot_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint('work_units = 1 AND (released_at IS NULL OR (slot_at IS NOT NULL AND released_at >= slot_at))', name='ck_creative_reservation'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('job_id')
    )
    op.create_index('ix_creative_reservation_day', 'creative_reservations', ['utc_day', 'business_id', 'actor_id'], unique=False)
    op.create_index('ix_creative_reservation_slot', 'creative_reservations', ['released_at', 'slot_at'], unique=False)

    op.execute("INSERT INTO creative_quota_state (id) VALUES (1)")
    with op.batch_alter_table("security_audit_events") as audit:
        audit.drop_constraint("ck_security_audit_action", type_="check")
        audit.create_check_constraint("ck_security_audit_action", "action IN ('login', 'logout', 'sessions_revoked', 'membership_created', 'membership_changed', 'content_approved', 'content_rejected', 'content_returned_to_draft', 'verification_requested', 'verification_confirmed', 'recovery_requested', 'recovery_confirmed', 'auth_rate_limit', 'generation_quota', 'restore_invalidation', 'retention_changed', 'creative_plan_created', 'creative_job_admitted', 'creative_job_canceled', 'creative_rejected', 'creative_approved', 'creative_asset_deleted')")


def downgrade():
    raise RuntimeError("Creative data requires forward recovery")
