"""Add single-use account tokens and shared authentication rate-limit buckets."""

import sqlalchemy as sa
from alembic import op


revision = "d7b43a09f3ce"
down_revision = "a2159d38e4c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_action_tokens",
        sa.Column("digest", sa.LargeBinary(32), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("purpose IN ('verify_email', 'reset_password')", name="ck_account_token_purpose"),
    )
    op.create_index("ix_account_action_tokens_user_id", "account_action_tokens", ["user_id"])
    op.create_index("ix_account_action_tokens_expires_at", "account_action_tokens", ["expires_at"])
    op.create_table(
        "auth_rate_limit_buckets",
        sa.Column("key_digest", sa.LargeBinary(32), primary_key=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_auth_rate_limit_buckets_expires_at", "auth_rate_limit_buckets", ["expires_at"])


def downgrade() -> None:
    op.drop_table("auth_rate_limit_buckets")
    op.drop_table("account_action_tokens")
