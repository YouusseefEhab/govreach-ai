from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic, time
from uuid import UUID, uuid4

from sqlalchemy import Uuid, and_, column, func, or_, select, table
from sqlalchemy.orm import Session

from app.core.mail_crypto import InvalidEnvelope, MailKeys, UnknownMailKey
from app.models import AccountMailJob as Job
from app.services import auth
from app.services.account_mail import AccountMailer, AccountPurpose, BoundedSMTPMailer, Deadline, SEND_TIMEOUT, SendOutcome


LEASE = timedelta(seconds=90)
DISPATCH_BUDGET = timedelta(seconds=SEND_TIMEOUT + 5)
MAX_ATTEMPTS = 4
eligible_jobs = table("account_mail_eligible", column("id", Uuid))


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    fence: UUID
    purpose: AccountPurpose
    digest: bytes = field(repr=False)
    version: str
    ciphertext: bytes = field(repr=False)
    deadline: Deadline


def _terminal(job: Job, status: str) -> None:
    job.status = status
    job.key_version = job.ciphertext = None
    job.claim_id = job.lease_expires_at = None


def database_now(db: Session) -> datetime:
    if db.get_bind().dialect.name == "postgresql":
        return db.scalar(select(func.clock_timestamp()))
    return auth.utc_now()


def claim_one(bind) -> tuple[bool, Claim | None]:
    with Session(bind) as db, db.begin():
        now = database_now(db)
        # Workers lock only outbox rows. The eligibility view reads account/token state without row locks.
        job = db.scalar(select(Job).where(
            Job.status.in_(("queued", "sending", "dispatching")),
            or_(Job.expires_at <= now,
                and_(Job.status == "queued", Job.next_attempt_at <= now),
                and_(Job.status.in_(("sending", "dispatching")), Job.lease_expires_at <= now)),
        ).order_by(Job.next_attempt_at, Job.id).limit(1).with_for_update(skip_locked=True))
        if job is None:
            return False, None
        wall, steady = time(), monotonic()
        now = database_now(db)
        job.updated_at = now
        if job.status == "dispatching":
            # An expired lease cannot prove that the process or relay has stopped.
            job.ambiguous_at = job.ambiguous_at or now
            _terminal(job, "ambiguous")
        elif auth.as_utc(job.expires_at) <= now:
            _terminal(job, "expired")
        elif not db.scalar(select(eligible_jobs.c.id).where(eligible_jobs.c.id == job.id)):
            _terminal(job, "cancelled")
        elif auth.as_utc(job.expires_at) <= now + DISPATCH_BUDGET:
            job.status = "queued"
            job.next_attempt_at = job.expires_at
            job.claim_id = job.lease_expires_at = None
        elif job.attempts >= MAX_ATTEMPTS:
            _terminal(job, "failed")
        else:
            job.status = "sending"
            job.claim_id = uuid4()
            job.lease_expires_at = now + LEASE
            seconds = min(SEND_TIMEOUT, (auth.as_utc(job.expires_at) - now).total_seconds(), LEASE.total_seconds())
            return True, Claim(job.id, job.claim_id, job.purpose, job.token_digest, job.key_version, job.ciphertext,
                               Deadline(wall + seconds, steady + seconds))
        return True, None


def _owned(db: Session, job_id: UUID, fence: UUID, status: str) -> Job | None:
    return db.scalar(select(Job).where(Job.id == job_id, Job.status == status, Job.claim_id == fence).with_for_update())


def begin_dispatch(bind, job_id: UUID, fence: UUID, deadline: Deadline) -> bool:
    with Session(bind) as db, db.begin():
        job = _owned(db, job_id, fence, "sending")
        if job is None or not db.scalar(select(eligible_jobs.c.id).where(eligible_jobs.c.id == job_id)):
            return False
        now = database_now(db)
        if (deadline.remaining() <= 0 or now >= min(auth.as_utc(job.lease_expires_at), auth.as_utc(job.expires_at))):
            return False
        # This commit owns the external side effect. An expired dispatch is never automatically replayed.
        job.status = "dispatching"
        job.updated_at = now
        job.attempts += 1
        return True


def dispatch_current(bind, job_id: UUID, fence: UUID) -> bool:
    with Session(bind) as db:
        # Also check after SMTP connection/authentication and before submitting the message.
        return db.scalar(select(Job.id).join(eligible_jobs, eligible_jobs.c.id == Job.id).where(
            Job.id == job_id, Job.status == "dispatching", Job.claim_id == fence,
            Job.lease_expires_at > func.clock_timestamp(), Job.expires_at > func.clock_timestamp(),
        )) is not None


def _defer(bind, claim: Claim) -> None:
    with Session(bind) as db, db.begin():
        job = _owned(db, claim.job_id, claim.fence, "sending")
        if job is None:
            return
        now = database_now(db)
        if now >= auth.as_utc(job.lease_expires_at):
            return
        # Missing keys or damaged envelopes are recoverable until expiry and use no SMTP attempt.
        job.status = "queued"
        job.next_attempt_at = now + timedelta(seconds=30)
        job.updated_at = now
        job.claim_id = job.lease_expires_at = None


def finish(bind, claim: Claim, outcome: SendOutcome) -> None:
    with Session(bind) as db, db.begin():
        job = _owned(db, claim.job_id, claim.fence, "dispatching")
        if job is None:
            return
        now = database_now(db)
        if now >= auth.as_utc(job.lease_expires_at):
            return
        job.updated_at = now
        if outcome == "accepted":
            _terminal(job, "sent")
            return
        if outcome == "ambiguous":
            job.ambiguous_at = job.ambiguous_at or now
            _terminal(job, "ambiguous")
            return
        next_attempt = now + timedelta(seconds=15 * 2 ** (job.attempts - 1))
        if (outcome == "retry" and job.attempts < MAX_ATTEMPTS
                and next_attempt + DISPATCH_BUDGET < auth.as_utc(job.expires_at)):
            job.status = "queued"
            job.next_attempt_at = next_attempt
            job.claim_id = job.lease_expires_at = None
        else:
            _terminal(job, "failed")


def process_one(bind, keys: MailKeys, mailer: AccountMailer | BoundedSMTPMailer) -> bool:
    processed, claim = claim_one(bind)
    if claim is None:
        return processed
    try:
        recipient, token = keys.open(claim.job_id, claim.purpose, claim.digest, claim.version, claim.ciphertext)
    except (UnknownMailKey, InvalidEnvelope):
        _defer(bind, claim)
        return True
    # Production takes the dispatch fence in the child, after its startup and immediately before SMTP.
    try:
        if isinstance(mailer, BoundedSMTPMailer):
            outcome = mailer.send_claim(recipient, claim.purpose, token, claim.job_id, claim.fence, claim.deadline)
        elif begin_dispatch(bind, claim.job_id, claim.fence, claim.deadline):
            outcome = mailer.send(recipient, claim.purpose, token)
        else:
            return True
    except Exception:
        outcome = "ambiguous"
    finish(bind, claim, outcome)
    return True
