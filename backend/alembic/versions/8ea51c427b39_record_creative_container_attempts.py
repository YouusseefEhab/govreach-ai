"""Record durable lifecycle evidence for container-backed creative attempts."""

from alembic import op
import sqlalchemy as sa


revision = "8ea51c427b39"
down_revision = "63f0a8de2b17"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "creative_container_attempts",
        sa.Column("reservation_id", sa.Uuid(), sa.ForeignKey("creative_reservations.id"), primary_key=True),
        sa.Column("fence", sa.Uuid(), nullable=False),
        sa.Column("nonce", sa.Uuid(), nullable=False, unique=True),
        sa.Column("phase", sa.String(10), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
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


def downgrade():
    raise RuntimeError("Creative data requires forward recovery. Container evidence is forward-only.")
