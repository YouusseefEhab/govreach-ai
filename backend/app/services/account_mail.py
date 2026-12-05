from dataclasses import dataclass
from email.message import EmailMessage
import json
from pathlib import Path
import signal
import smtplib
import ssl
import subprocess
import sys
from time import monotonic, time
from typing import Callable, Literal, Protocol
from urllib.parse import urlencode
from uuid import UUID

from app.core.config import AuthSMTP, settings
from app.core.mail_crypto import MailUnavailable


AccountPurpose = Literal["verify_email", "reset_password"]
SendOutcome = Literal["accepted", "retry", "rejected", "ambiguous"]
OUTCOMES: tuple[SendOutcome, ...] = ("accepted", "retry", "rejected", "ambiguous")
SEND_TIMEOUT = 30


@dataclass(frozen=True)
class Deadline:
    wall: float
    steady: float

    def remaining(self) -> float:
        return min(self.wall - time(), self.steady - monotonic())


class AccountMailer(Protocol):
    def send(self, address: str, purpose: AccountPurpose, token: str) -> SendOutcome: ...


class FakeAccountMailer:
    def send(self, address: str, purpose: AccountPurpose, token: str) -> SendOutcome:
        return "accepted"


@dataclass(frozen=True)
class SMTPAccountMailer:
    config: AuthSMTP
    origin: str

    def send(self, address: str, purpose: AccountPurpose, token: str, *,
             authorize: Callable[[], bool] | None = None, before_data: Callable[[], bool] | None = None,
             deadline: Deadline | None = None) -> SendOutcome:
        path = "/verify-email" if purpose == "verify_email" else "/reset-password"
        # Fragments keep the email and token out of HTTP request URLs and access logs.
        url = f"{self.origin}{path}#{urlencode({'email': address, 'token': token})}"
        message = EmailMessage()
        message["From"] = self.config.sender
        message["To"] = address
        message["Subject"] = "Verify your MarketPilot AI account" if purpose == "verify_email" else "Reset your MarketPilot AI password"
        message.set_content(f"Open this short-lived, single-use link:\n\n{url}\n\nIf you did not request it, ignore this email.")
        smtp = None
        sending = False
        try:
            context = ssl.create_default_context()
            if authorize is not None and not authorize():
                return "retry"
            remaining = deadline.remaining() if deadline is not None else 8
            if remaining <= 0:
                return "retry"
            smtp = smtplib.SMTP_SSL(self.config.host, self.config.port, timeout=min(8, remaining), context=context)
            smtp.login(self.config.username, self.config.password.get_secret_value())
            if before_data is not None and not before_data():
                return "rejected"
            if deadline is not None and deadline.remaining() <= 0:
                return "retry"
            sending = True
            refused = smtp.send_message(message)
            return _reply_outcome(refused[address][0]) if refused else "accepted"
        except smtplib.SMTPRecipientsRefused as error:
            return _reply_outcome(error.recipients.get(address, (0, b""))[0])
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPConnectError,
                smtplib.SMTPAuthenticationError, smtplib.SMTPHeloError) as error:
            return _reply_outcome(error.smtp_code)
        except Exception:
            return "ambiguous" if sending else "retry"
        finally:
            if smtp is not None:
                # Acceptance is the DATA reply. A disconnect during QUIT must not turn it into a retry.
                try:
                    smtp.close()
                except OSError:
                    pass


def _reply_outcome(code: int) -> SendOutcome:
    if 400 <= code < 500:
        return "retry"
    if 500 <= code < 600:
        return "rejected"
    return "ambiguous"


def load_smtp_file(path: Path | None) -> AuthSMTP:
    try:
        if path is None:
            raise ValueError
        with path.open(encoding="utf-8") as file:
            raw = file.read(8193)
        if len(raw) > 8192:
            raise ValueError
        return AuthSMTP.model_validate_json(raw)
    except (OSError, ValueError):
        raise MailUnavailable from None


class BoundedSMTPMailer:
    def send_claim(self, address: str, purpose: AccountPurpose, token: str, job_id: UUID, fence: UUID,
                   deadline: Deadline) -> SendOutcome:
        remaining = deadline.remaining()
        if remaining <= 0:
            return "retry"
        # The subprocess has no descendants. run() kills and reaps it on timeout.
        try:
            result = subprocess.run(
                [sys.executable, "-m", "app.services.account_mail"],
                input=json.dumps([address, purpose, token, str(job_id), str(fence), deadline.wall, deadline.steady]).encode("ascii"),
                timeout=remaining,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "ambiguous"
        return OUTCOMES[result.returncode] if 0 <= result.returncode < len(OUTCOMES) else "ambiguous"


def _smtp_child() -> int:
    if (settings.app_env != "pilot" or settings.pilot_process != "mail"
            or settings.auth_mail_transport != "smtp" or not settings.auth_trusted_origin
            or not hasattr(signal, "setitimer")):
        return OUTCOMES.index("retry")
    try:
        address, purpose, token, job_id, fence, wall, steady = json.loads(sys.stdin.buffer.read(4096))
        deadline = Deadline(wall, steady)
        remaining = deadline.remaining()
        if not 0 < remaining <= SEND_TIMEOUT:
            return OUTCOMES.index("retry")
        # Survives supervisor death. The parent and child share host clocks, and the absolute
        # deadline includes spawn/import time. The monotonic bound survives wall-clock rollback.
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        config = load_smtp_file(settings.auth_mail_smtp_file)
        from app.core.database import engine
        from app.services.mail_outbox import begin_dispatch, dispatch_current

        job, claim = UUID(job_id), UUID(fence)

        return OUTCOMES.index(SMTPAccountMailer(config, settings.auth_trusted_origin).send(
            address, purpose, token, authorize=lambda: begin_dispatch(engine, job, claim, deadline),
            before_data=lambda: dispatch_current(engine, job, claim), deadline=deadline,
        ))
    except Exception:
        return OUTCOMES.index("ambiguous")


if __name__ == "__main__":
    raise SystemExit(_smtp_child())
