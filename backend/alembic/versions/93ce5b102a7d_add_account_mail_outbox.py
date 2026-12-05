"""Add the encrypted account mail queue and restricted eligibility view."""

from alembic import op
import sqlalchemy as sa


revision = "93ce5b102a7d"
down_revision = "f42bc913a6e0"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "account_mail_outbox",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("token_digest", sa.LargeBinary(32), sa.ForeignKey("account_action_tokens.digest", ondelete="CASCADE"),
                  unique=True, nullable=True),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ambiguous_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("key_version", sa.String(24), nullable=True),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=True),
        sa.CheckConstraint("purpose IN ('verify_email', 'reset_password')", name="ck_account_mail_purpose"),
        sa.CheckConstraint("status IN ('queued', 'sending', 'dispatching', 'sent', 'failed', 'ambiguous', 'cancelled', 'expired', 'suppressed')",
                           name="ck_account_mail_status"),
        sa.CheckConstraint("attempts BETWEEN 0 AND 4", name="ck_account_mail_attempts"),
        sa.CheckConstraint(
            "(status IN ('queued', 'sending', 'dispatching') AND ciphertext IS NOT NULL AND key_version IS NOT NULL AND token_digest IS NOT NULL)"
            " OR (status NOT IN ('queued', 'sending', 'dispatching') AND ciphertext IS NULL AND key_version IS NULL)",
            name="ck_account_mail_envelope",
        ),
        sa.CheckConstraint(
            "(status IN ('sending', 'dispatching') AND claim_id IS NOT NULL AND lease_expires_at IS NOT NULL)"
            " OR (status NOT IN ('sending', 'dispatching') AND claim_id IS NULL AND lease_expires_at IS NULL)",
            name="ck_account_mail_lease",
        ),
    )
    op.create_index("ix_account_mail_due", "account_mail_outbox", ["status", "next_attempt_at"])
    op.create_index("ix_account_mail_lease", "account_mail_outbox", ["status", "lease_expires_at"])
    op.create_index("ix_account_mail_expiry", "account_mail_outbox", ["status", "expires_at"])
    barrier = " WITH (security_barrier = true)" if op.get_context().dialect.name == "postgresql" else ""
    op.execute(f"""
        CREATE VIEW account_mail_eligible{barrier} AS
        SELECT job.id
        FROM account_mail_outbox AS job
        JOIN account_action_tokens AS token ON token.digest = job.token_digest AND token.purpose = job.purpose
        JOIN users AS account ON account.id = token.user_id
        WHERE token.consumed_at IS NULL AND token.expires_at = job.expires_at AND account.disabled_at IS NULL
          AND ((token.purpose = 'verify_email' AND account.email_verified_at IS NULL)
               OR (token.purpose = 'reset_password' AND account.email_verified_at IS NOT NULL))
    """)


def downgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Mail outbox downgrade requires a live empty-queue check")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql("LOCK TABLE account_mail_outbox IN ACCESS EXCLUSIVE MODE")
    else:
        connection.exec_driver_sql("UPDATE account_mail_outbox SET attempts = attempts WHERE 1 = 0")
    if connection.exec_driver_sql("SELECT 1 FROM account_mail_outbox LIMIT 1").scalar() is not None:
        raise RuntimeError("Mail outbox downgrade requires an empty queue")
    op.execute("DROP VIEW account_mail_eligible")
    op.drop_table("account_mail_outbox")
