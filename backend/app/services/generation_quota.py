from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import ceil
from uuid import UUID, uuid4

from sqlalchemy import case, func, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import GenerationQuotaState as Quota, GenerationReservation as Reservation
from app.providers.text import GenerationError, TextProvider
from app.schemas.generation import OutputLanguage, TextPackage
from app.services import auth, security_audit
from app.services.tenant import TenantContext


def _now(db: Session) -> datetime:
    if db.get_bind().dialect.name == "postgresql":
        return db.scalar(select(func.clock_timestamp())).astimezone(timezone.utc)
    return auth.utc_now()


def _counts(db: Session, tenant: TenantContext, condition) -> tuple[int, int, int]:
    return db.execute(select(
        func.count(case((Reservation.user_id == tenant.user_id, 1))),
        func.count(case((Reservation.business_id == tenant.business_id, 1))),
        func.count(),
    ).where(condition)).one()


def _policy_digest() -> str:
    bound = settings.gemini_cost_bound
    policy = {
        "limits": settings.generation_limits.model_dump(),
        "gemini_bound": bound.model_dump() if bound is not None else None,
        "gemini_model": settings.gemini_model,
    }
    return sha256(json.dumps(policy, sort_keys=True).encode("utf-8")).hexdigest()


def reserve(db: Session, tenant: TenantContext, provider: TextProvider) -> UUID:
    quote = getattr(provider, "max_charge_microusd", None)
    # A live call must never use a diagnostic's rollback-only outer transaction.
    if not callable(quote) or (provider.provider_name != "fake" and isinstance(db.get_bind(), Connection)):
        raise GenerationError(503, "Generation cost bound is unavailable")
    try:
        charge = quote()
    except GenerationError:
        raise
    except Exception:
        raise GenerationError(503, "Generation cost bound is unavailable") from None
    if type(charge) is not int or not 0 < charge <= 10**15:
        raise GenerationError(503, "Generation cost bound is unavailable")

    limits = settings.generation_limits
    digest = _policy_digest()
    try:
        # UPDATE takes the shared admission lock on PostgreSQL and serializes SQLite writers.
        # Callers already hold user, session, membership and campaign locks. No code takes those
        # locks after this gate, and the commit below releases every lock before dispatch.
        state = db.execute(update(Quota).where(Quota.id == 1)
                           .values(spent_microusd=Quota.spent_microusd)
                           .returning(Quota.spent_microusd, Quota.policy_digest)).one_or_none()
        if state is None or state.policy_digest not in (None, digest):
            raise GenerationError(503, "Generation quota unavailable")

        now = _now(db)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        used = _counts(db, tenant, Reservation.window_start == day)
        active = _counts(db, tenant, Reservation.released_at.is_(None))
        # The gate can block. Use fresh session state and time after the last lock wait.
        auth.recheck_locked_session(db, tenant.user_id, tenant.session_id)

        if state.spent_microusd + charge > limits.spend_ceiling_microusd:
            raise GenerationError(429, "Generation spend ceiling reached")
        daily_caps = (limits.user_requests_per_day, limits.business_requests_per_day, limits.global_requests_per_day)
        if any(count >= cap for count, cap in zip(used, daily_caps)):
            retry = max(1, ceil((day + timedelta(days=1) - now).total_seconds()))
            raise GenerationError(429, "Daily generation quota exhausted", retry_after=retry)
        caps = (limits.user_concurrency, limits.business_concurrency, limits.global_concurrency)
        if any(count >= cap for count, cap in zip(active, caps)):
            raise GenerationError(429, "Generation concurrency limit reached")

        reservation_id = uuid4()
        db.add(Reservation(
            id=reservation_id, user_id=tenant.user_id, business_id=tenant.business_id,
            window_start=day, reserved_at=now, review_after=now + timedelta(seconds=limits.review_after_seconds),
            charge_microusd=charge,
        ))
        db.execute(update(Quota).where(Quota.id == 1).values(
            spent_microusd=state.spent_microusd + charge, policy_digest=digest,
        ))
        db.commit()
        return reservation_id
    except SQLAlchemyError:
        db.rollback()
        raise GenerationError(503, "Generation quota unavailable") from None
    except GenerationError as exc:
        db.rollback()
        if exc.status_code == 429:
            security_audit.record_denial(db, "generation_quota", actor=tenant.user_id, business=tenant.business_id)
        raise
    except auth.InvalidSession:
        db.rollback()
        raise


def _release_after_provider_finished(db: Session, reservation_id: UUID) -> None:
    """Free a slot after a confirmed terminal result. The charge is irreversible."""
    try:
        db.execute(update(Reservation).where(Reservation.id == reservation_id, Reservation.released_at.is_(None))
                   .values(released_at=_now(db)))
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise GenerationError(503, "Generation quota unavailable") from None


def generate_reserved(
    db: Session, tenant: TenantContext, provider: TextProvider,
    system_instruction: str, input_data: str, languages: set[OutputLanguage],
) -> dict[OutputLanguage, TextPackage]:
    reservation_id = reserve(db, tenant, provider)
    try:
        packages = provider.generate(system_instruction, input_data, languages)
    except GenerationError as exc:
        if exc.provider_finished:
            _release_after_provider_finished(db, reservation_id)
        raise
    except Exception:
        # A timeout or crash with no confirmed terminal result retains the slot.
        raise GenerationError(503, "Generation provider unavailable") from None
    _release_after_provider_finished(db, reservation_id)
    return packages
