from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, LargeBinary, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AccountActionToken(Base):
    __tablename__ = "account_action_tokens"
    __table_args__ = (CheckConstraint("purpose IN ('verify_email', 'reset_password')", name="ck_account_token_purpose"),)

    digest: Mapped[bytes] = mapped_column(LargeBinary(32), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthRateLimitBucket(Base):
    __tablename__ = "auth_rate_limit_buckets"

    key_digest: Mapped[bytes] = mapped_column(LargeBinary(32), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(BigInteger, index=True)


class AccountMailJob(Base):
    __tablename__ = "account_mail_outbox"
    __table_args__ = (
        CheckConstraint("purpose IN ('verify_email', 'reset_password')", name="ck_account_mail_purpose"),
        CheckConstraint("status IN ('queued', 'sending', 'dispatching', 'sent', 'failed', 'ambiguous', 'cancelled', 'expired', 'suppressed')",
                        name="ck_account_mail_status"),
        CheckConstraint("attempts BETWEEN 0 AND 4", name="ck_account_mail_attempts"),
        CheckConstraint(
            "(status IN ('queued', 'sending', 'dispatching') AND ciphertext IS NOT NULL AND key_version IS NOT NULL AND token_digest IS NOT NULL)"
            " OR (status NOT IN ('queued', 'sending', 'dispatching') AND ciphertext IS NULL AND key_version IS NULL)",
            name="ck_account_mail_envelope",
        ),
        CheckConstraint(
            "(status IN ('sending', 'dispatching') AND claim_id IS NOT NULL AND lease_expires_at IS NOT NULL)"
            " OR (status NOT IN ('sending', 'dispatching') AND claim_id IS NULL AND lease_expires_at IS NULL)",
            name="ck_account_mail_lease",
        ),
        Index("ix_account_mail_due", "status", "next_attempt_at"),
        Index("ix_account_mail_lease", "status", "lease_expires_at"),
        Index("ix_account_mail_expiry", "status", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    token_digest: Mapped[bytes | None] = mapped_column(
        LargeBinary(32), ForeignKey("account_action_tokens.digest", ondelete="CASCADE"), unique=True,
    )
    purpose: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(12))
    attempts: Mapped[int] = mapped_column(Integer)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_id: Mapped[UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ambiguous_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    key_version: Mapped[str | None] = mapped_column(String(24))
    ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
