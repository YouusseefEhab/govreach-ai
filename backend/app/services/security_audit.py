"""Fixed-schema audit writes. Never pass request or provider data."""

from datetime import datetime, timezone
import logging
from uuid import UUID, uuid4

from sqlalchemy import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.security_audit import SecurityAuditEvent


logger = logging.getLogger(__name__)


def append(
    db: Session, action: str, outcome: str = "success", *, actor: UUID | None = None,
    business: UUID | None = None,
) -> None:
    # Core INSERT without RETURNING lets the runtime role write without SELECT.
    db.execute(insert(SecurityAuditEvent.__table__).values(
        id=uuid4(), actor_user_id=actor, business_id=business,
        action=action, outcome=outcome, occurred_at=datetime.now(timezone.utc),
    ))


def record_denial(db: Session, action: str, *, actor: UUID | None = None, business: UUID | None = None) -> None:
    """Call after the denied operation has rolled back or completed."""
    try:
        append(db, action, "denied", actor=actor, business=business)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.warning("Security audit denial could not be recorded")
