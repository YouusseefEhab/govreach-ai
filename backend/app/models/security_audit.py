from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SecurityAuditEvent(Base):
    __tablename__ = "security_audit_events"
    __table_args__ = (
        CheckConstraint(
            "action IN ('login', 'logout', 'sessions_revoked', 'membership_created', 'membership_changed', "
            "'content_approved', 'content_rejected', 'content_returned_to_draft', 'verification_requested', "
            "'verification_confirmed', 'recovery_requested', 'recovery_confirmed', 'auth_rate_limit', "
            "'generation_quota', 'restore_invalidation', 'retention_changed', 'creative_plan_created', "
            "'creative_job_admitted', 'creative_job_canceled', 'creative_rejected', "
            "'creative_approved', 'creative_asset_deleted', 'creative_changes_requested')",
            name="ck_security_audit_action",
        ),
        CheckConstraint("outcome IN ('success', 'denied')", name="ck_security_audit_outcome"),
        Index("ix_security_audit_occurred", "occurred_at", "id"),
        Index("ix_security_audit_action_occurred", "action", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    # Historical attribution survives user and business removal.
    actor_user_id: Mapped[UUID | None] = mapped_column(Uuid)
    business_id: Mapped[UUID | None] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(8))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
