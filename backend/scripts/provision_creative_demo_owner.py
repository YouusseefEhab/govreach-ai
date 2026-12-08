"""Create one verified synthetic account in the local creative demo database."""

from getpass import GetPassWarning, getpass
import os
import warnings

from pydantic_settings import SettingsError
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.recovery_guard import PILOT_SCHEMA_REVISION, require_released_database
from app.core.security import hash_password, normalize_email, validate_mailbox
from app.schemas.auth import validate_password_strength


DEMO_DATABASE = "marketpilot_creative_demo"
DEMO_HOST = "127.0.0.1"
DEMO_ORIGIN = "https://127.0.0.1:8443"


class ProvisioningRefused(Exception):
    pass


def _verify_database(connection):
    if connection.scalar(text("SELECT pg_catalog.current_database()")) != DEMO_DATABASE:
        raise ProvisioningRefused("Connected database is not the creative demo database.")
    try:
        require_released_database(connection)
    except RuntimeError:
        raise ProvisioningRefused("The creative demo database is on recovery hold.") from None
    if connection.scalars(text("SELECT version_num FROM public.alembic_version")).all() != [PILOT_SCHEMA_REVISION]:
        raise ProvisioningRefused("The creative demo database requires the current migration head.")


def _credentials():
    try:
        email = validate_mailbox(input("Synthetic demo email: ").strip())
        normalized = normalize_email(email)
        # getpass can fall back to echoed input when a terminal is unavailable.
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Demo passphrase (at least 16 characters): ")
            if not 16 <= len(password) <= 128 or password != getpass("Repeat passphrase: "):
                raise ProvisioningRefused("Passphrase validation failed.")
        validate_password_strength(password, normalized)
    except ValueError:
        raise ProvisioningRefused("Enter a valid mailbox and a strong passphrase.") from None
    except (EOFError, KeyboardInterrupt, GetPassWarning):
        raise ProvisioningRefused("Provisioning requires an interactive terminal with hidden input.") from None
    return email, normalized, password


def main():
    # Refuse an explicit pilot invocation before settings can read pilot credential files.
    if os.environ.get("APP_ENV", "development") != "development":
        print("Refused. Creative demo provisioning is development only.")
        return 1
    try:
        from app.core.config import settings

        url = make_url(settings.database_url)
    except (ArgumentError, SettingsError, ValueError, OSError):
        print("Refused. Invalid creative demo configuration.")
        return 1
    if (url.drivername != "postgresql+psycopg" or url.host != DEMO_HOST or url.port != 5432
            or url.database != DEMO_DATABASE or not url.username or url.query
            or settings.app_env != "development" or settings.pilot_process is not None
            or settings.auth_trusted_origin != DEMO_ORIGIN or settings.auth_registration_enabled
            or settings.auth_smtp is not None or settings.auth_mail_transport == "smtp"
            or settings.auth_mail_smtp_file is not None or not settings.creative_demo_enabled
            or os.environ.get("PGSERVICE") or os.environ.get("PGSERVICEFILE")):
        print("Refused. Use the closed local creative demo configuration.")
        return 1

    from app.models import User
    from app.services.auth import utc_now

    # An explicit hostaddr prevents libpq's PGHOSTADDR from redirecting the loopback connection.
    engine = create_engine(url, hide_parameters=True, connect_args={
        "hostaddr": DEMO_HOST, "connect_timeout": 5, "gssencmode": "disable", "options": "-csearch_path=public",
    })
    try:
        with engine.connect() as connection:
            with connection.begin():
                _verify_database(connection)
                connection.execute(select(User).limit(0)).close()
            email, normalized, password = _credentials()
            with Session(connection) as db, db.begin():
                _verify_database(db.connection())
                if db.scalar(select(User.id).where(User.email_normalized == normalized)) is not None:
                    raise ProvisioningRefused("This synthetic demo account already exists. No account was changed.")
                db.add(User(email=email, email_normalized=normalized, password_hash=hash_password(password),
                            email_verified_at=utc_now()))
    except ProvisioningRefused as error:
        print(f"Refused. {error}")
        return 1
    except IntegrityError as error:
        if getattr(getattr(error.orig, "diag", None), "constraint_name", None) == "uq_users_email_normalized":
            print("Refused. This synthetic demo account already exists. No account was changed.")
        else:
            print("Could not create the synthetic demo account.")
        return 1
    except SQLAlchemyError:
        print("Could not create the synthetic demo account. Check database availability and migrations.")
        return 1
    finally:
        engine.dispose()
    print("Synthetic demo account created. Sign in and create a demo business in the UI.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
