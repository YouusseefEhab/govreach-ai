"""Add an append-only security audit table for pilot roles."""

from alembic import op
import sqlalchemy as sa


revision = "b7e4c92af016"
down_revision = "93ce5b102a7d"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "security_audit_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid()),
        sa.Column("business_id", sa.Uuid()),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("outcome", sa.String(8), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "action IN ('login', 'logout', 'sessions_revoked', 'membership_created', 'membership_changed', "
            "'content_approved', 'content_rejected', 'content_returned_to_draft', 'verification_requested', "
            "'verification_confirmed', 'recovery_requested', 'recovery_confirmed', 'auth_rate_limit', "
            "'generation_quota', 'restore_invalidation', 'retention_changed')",
            name="ck_security_audit_action",
        ),
        sa.CheckConstraint("outcome IN ('success', 'denied')", name="ck_security_audit_outcome"),
    )
    op.create_index("ix_security_audit_occurred", "security_audit_events", ["occurred_at", "id"])
    op.create_index("ix_security_audit_action_occurred", "security_audit_events", ["action", "occurred_at"])
    if op.get_context().dialect.name == "postgresql":
        # Qualify the audit table with the actual migration schema, including isolated test schemas.
        context = op.get_context()
        name = "public" if context.as_sql else op.get_bind().scalar(sa.text("SELECT current_schema()"))
        schema = context.dialect.identifier_preparer.quote_identifier(name)
        op.execute(f"""
            CREATE FUNCTION {schema}.record_membership_change() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog AS $$
            BEGIN
                IF TG_OP = 'UPDATE' AND NEW.role IS NOT DISTINCT FROM OLD.role THEN
                    RETURN NULL;
                END IF;
                INSERT INTO {schema}.security_audit_events (id, business_id, action, outcome, occurred_at)
                VALUES (gen_random_uuid(), OLD.business_id, 'membership_changed', 'success', clock_timestamp());
                RETURN NULL;
            END;
            $$
        """)
        op.execute(f"""
            CREATE TRIGGER membership_security_audit AFTER UPDATE OF role OR DELETE ON {schema}.memberships
            FOR EACH ROW EXECUTE FUNCTION {schema}.record_membership_change()
        """)


def downgrade():
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError("Security audit downgrade requires an empty audit table")
    if context.dialect.name == "postgresql":
        # Quiesce app writers before downgrade. Hold this lock through the emptiness check and drop.
        op.execute("LOCK TABLE security_audit_events IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT 1 FROM security_audit_events LIMIT 1")):
        raise RuntimeError("Security audit downgrade would destroy retained evidence")
    if context.dialect.name == "postgresql":
        op.execute("DROP TRIGGER membership_security_audit ON memberships")
        op.execute("DROP FUNCTION record_membership_change()")
    op.drop_table("security_audit_events")
