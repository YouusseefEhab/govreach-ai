"""Add a shared generation spend ledger and durable concurrency reservations."""

import sqlalchemy as sa
from alembic import op


revision = "f42bc913a6e0"
down_revision = "d7b43a09f3ce"
branch_labels = None
depends_on = None


def upgrade() -> None:
    state = op.create_table(
        "generation_quota_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("spent_microusd", sa.BigInteger(), nullable=False),
        sa.Column("policy_digest", sa.String(64), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_generation_quota_singleton"),
        sa.CheckConstraint("spent_microusd >= 0", name="ck_generation_quota_spent"),
    )
    op.bulk_insert(state, [{"id": 1, "spent_microusd": 0}])
    op.create_table(
        "generation_reservations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("business_id", sa.Uuid(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("review_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("charge_microusd", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("charge_microusd > 0", name="ck_generation_reservation_charge"),
    )
    op.create_index("ix_generation_reservations_window_start", "generation_reservations", ["window_start"])
    op.create_index("ix_generation_reservations_released_at", "generation_reservations", ["released_at"])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Generation quota downgrade requires a live empty-ledger check")
    connection = op.get_bind()
    # Prevent admission or slot updates between the check and the drop.
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(
            "LOCK TABLE generation_quota_state, generation_reservations IN ACCESS EXCLUSIVE MODE"
        )
    else:
        connection.exec_driver_sql(
            "UPDATE generation_quota_state SET spent_microusd = spent_microusd WHERE id = 1"
        )
    spent = connection.exec_driver_sql("SELECT spent_microusd FROM generation_quota_state WHERE id = 1").scalar()
    reservation = connection.exec_driver_sql("SELECT 1 FROM generation_reservations LIMIT 1").scalar()
    if spent != 0 or reservation is not None:
        raise RuntimeError("Generation quota downgrade requires an empty ledger")
    op.drop_table("generation_reservations")
    op.drop_table("generation_quota_state")
