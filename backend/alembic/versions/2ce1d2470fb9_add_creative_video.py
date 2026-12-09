"""Add synthetic video to the existing creative catalog and work ledger."""

from alembic import op
import sqlalchemy as sa


revision = "2ce1d2470fb9"
down_revision = "e81b74ac290d"
branch_labels = None
depends_on = None


IMAGE_ASSET = "kind IN ('upload','generated') AND mime_type = 'image/png'"
IMAGE_ONLY = " AND duration_ms IS NULL AND fps IS NULL AND codec IS NULL"
VIDEO_ASSET = (
    "kind = 'generated' AND mime_type = 'video/mp4' AND duration_ms IS NOT NULL AND duration_ms BETWEEN 6000 AND 15000 "
    "AND fps IS NOT NULL AND fps BETWEEN 1 AND 30 AND codec IS NOT NULL AND codec = 'h264' "
    "AND width <= 720 AND height <= 720 AND width % 2 = 0 AND height % 2 = 0"
)
RELEASE = " AND (released_at IS NULL OR (slot_at IS NOT NULL AND released_at >= slot_at))"


def upgrade():
    with op.batch_alter_table("creative_assets") as batch:
        batch.add_column(sa.Column("duration_ms", sa.Integer()))
        batch.add_column(sa.Column("fps", sa.SmallInteger()))
        batch.add_column(sa.Column("codec", sa.String(8)))
        batch.drop_constraint("ck_creative_asset_type", type_="check")
        batch.create_check_constraint("ck_creative_asset_type", f"({IMAGE_ASSET}{IMAGE_ONLY}) OR ({VIDEO_ASSET})")
    with op.batch_alter_table("creative_jobs") as batch:
        batch.add_column(sa.Column("duration_seconds", sa.SmallInteger()))
        batch.create_check_constraint("ck_creative_job_duration", "duration_seconds IS NULL OR duration_seconds BETWEEN 6 AND 15")
    with op.batch_alter_table("creative_job_inputs") as batch:
        batch.add_column(sa.Column("asset_digest", sa.String(64)))
        batch.create_check_constraint("ck_creative_input_digest", "asset_digest IS NULL OR length(asset_digest) = 64")
    op.add_column("creative_quota_state", sa.Column("video_policy_digest", sa.String(64)))
    with op.batch_alter_table("creative_reservations") as batch:
        batch.drop_constraint("ck_creative_reservation", type_="check")
        batch.create_check_constraint("ck_creative_reservation", "(work_units = 1 OR work_units BETWEEN 6 AND 15)" + RELEASE)


def downgrade():
    # Retain video and outstanding work evidence by refusing a lossy downgrade.
    connection = op.get_bind()
    if any(connection.scalar(sa.text(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1")) for table, condition in (
        ("creative_jobs", "duration_seconds IS NOT NULL"), ("creative_assets", "mime_type = 'video/mp4'"),
        ("creative_reservations", "work_units <> 1"),
    )):
        raise RuntimeError("Creative video records require the current schema")
    with op.batch_alter_table("creative_reservations") as batch:
        batch.drop_constraint("ck_creative_reservation", type_="check")
        batch.create_check_constraint("ck_creative_reservation", "work_units = 1" + RELEASE)
    op.drop_column("creative_quota_state", "video_policy_digest")
    with op.batch_alter_table("creative_job_inputs") as batch:
        batch.drop_constraint("ck_creative_input_digest", type_="check")
        batch.drop_column("asset_digest")
    with op.batch_alter_table("creative_jobs") as batch:
        batch.drop_constraint("ck_creative_job_duration", type_="check")
        batch.drop_column("duration_seconds")
    with op.batch_alter_table("creative_assets") as batch:
        batch.drop_constraint("ck_creative_asset_type", type_="check")
        batch.create_check_constraint("ck_creative_asset_type", IMAGE_ASSET)
        batch.drop_column("codec")
        batch.drop_column("fps")
        batch.drop_column("duration_ms")
