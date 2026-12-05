"""Poll the private pilot outbox using its dedicated database identity."""

import logging
from time import sleep

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.database import engine, verify_pilot_database
from app.core.mail_crypto import MailUnavailable, load_mail_keys
from app.services.account_mail import BoundedSMTPMailer, FakeAccountMailer, load_smtp_file
from app.services.mail_outbox import process_one


def run() -> None:
    if settings.app_env != "pilot" or settings.pilot_process != "mail":
        raise SystemExit("Mail worker requires the pilot mail process profile")
    try:
        with engine.connect() as connection:
            verify_pilot_database(connection, process="mail", require_head=True)
        if settings.auth_mail_transport == "smtp":
            load_smtp_file(settings.auth_mail_smtp_file)
            mailer = BoundedSMTPMailer()
        else:
            mailer = FakeAccountMailer()
    except (SQLAlchemyError, MailUnavailable):
        raise SystemExit("Pilot mail startup verification failed") from None

    while True:
        try:
            keys = load_mail_keys(settings.auth_mail_keyring_file, pilot=True)
            if not process_one(engine, keys, mailer):
                sleep(2)
        except (SQLAlchemyError, MailUnavailable):
            logging.getLogger(__name__).warning("Account mail queue or keyring unavailable")
            sleep(5)
