from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class GenerationQuotaState(Base):
    __tablename__ = "generation_quota_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_generation_quota_singleton"),
        CheckConstraint("spent_microusd >= 0", name="ck_generation_quota_spent"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    spent_microusd: Mapped[int] = mapped_column(BigInteger)
    policy_digest: Mapped[str | None] = mapped_column(String(64))


class GenerationReservation(Base):
    __tablename__ = "generation_reservations"
    __table_args__ = (CheckConstraint("charge_microusd > 0", name="ck_generation_reservation_charge"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    # Keep charges and unresolved slots even if the account, business, or campaign is removed.
    user_id: Mapped[UUID] = mapped_column(Uuid)
    business_id: Mapped[UUID] = mapped_column(Uuid)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    review_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    charge_microusd: Mapped[int] = mapped_column(BigInteger)
