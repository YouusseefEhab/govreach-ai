from dataclasses import dataclass
from email.message import EmailMessage
import smtplib
import ssl
from typing import Literal, Protocol
from urllib.parse import urlencode

from app.core.config import AuthSMTP, settings


AccountPurpose = Literal["verify_email", "reset_password"]


class AccountMailer(Protocol):
    def send(self, address: str, purpose: AccountPurpose, token: str) -> None: ...


class MailUnavailable(Exception):
    pass


@dataclass(frozen=True)
class SMTPAccountMailer:
    config: AuthSMTP
    origin: str

    def send(self, address: str, purpose: AccountPurpose, token: str) -> None:
        path = "/verify-email" if purpose == "verify_email" else "/reset-password"
        # Fragments keep the email and token out of HTTP request URLs and access logs.
        url = f"{self.origin}{path}#{urlencode({'email': address, 'token': token})}"
        message = EmailMessage()
        message["From"] = self.config.sender
        message["To"] = address
        message["Subject"] = "Verify your MarketPilot AI account" if purpose == "verify_email" else "Reset your MarketPilot AI password"
        message.set_content(f"Open this short-lived, single-use link:\n\n{url}\n\nIf you did not request it, ignore this email.")
        with smtplib.SMTP_SSL(self.config.host, self.config.port, timeout=10, context=ssl.create_default_context()) as smtp:
            smtp.login(self.config.username, self.config.password.get_secret_value())
            smtp.send_message(message)


def get_account_mailer() -> AccountMailer:
    if settings.auth_smtp is None or settings.auth_trusted_origin is None:
        raise MailUnavailable
    return SMTPAccountMailer(settings.auth_smtp, settings.auth_trusted_origin)
