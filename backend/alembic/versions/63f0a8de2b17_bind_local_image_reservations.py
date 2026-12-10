"""Bind synthetic local image jobs to durable profile reservations."""

from alembic import op
import sqlalchemy as sa


revision = "63f0a8de2b17"
down_revision = "4d3b0b857a12"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("creative_reservations", sa.Column(
        "local_image_profile_digest", sa.String(64),
        sa.CheckConstraint(
            "local_image_profile_digest IS NULL OR (length(local_image_profile_digest) = 64 AND work_units = 1)",
            name="ck_creative_local_image_profile",
        ),
    ))
    active = sa.text("local_image_profile_digest IS NOT NULL AND slot_at IS NOT NULL AND released_at IS NULL")
    op.create_index("uq_creative_local_image_slot", "creative_reservations", ["work_units"],
                    unique=True, postgresql_where=active, sqlite_where=active)


def downgrade():
    raise RuntimeError("Creative data requires forward recovery")
