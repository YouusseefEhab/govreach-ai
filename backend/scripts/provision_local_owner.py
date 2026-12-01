"""Create one verified user on the closed, loopback Windows development stack."""

from getpass import getpass

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password, normalize_email, validate_mailbox
from app.schemas.auth import validate_password_strength


DEV_ORIGIN = "https://127.0.0.1:8443"


def main():
    try:
        url = make_url(settings.database_url)
    except (ArgumentError, ValueError):
        print("Refused. Invalid local database configuration.")
        return 1
    if (url.drivername != "postgresql+psycopg" or url.host != "127.0.0.1" or url.port != 5432
            or url.database != "govreach" or url.query or settings.auth_trusted_origin != DEV_ORIGIN
            or settings.auth_registration_enabled or settings.auth_smtp is not None):
        print("Refused. This command requires the closed local Docker development configuration.")
        return 1
    try:
        email = validate_mailbox(input("Local developer email: ").strip())
        normalized = normalize_email(email)
        password = getpass("Local passphrase (at least 16 characters): ")
        if not 16 <= len(password) <= 128 or password != getpass("Repeat passphrase: "):
            print("Passphrase validation failed.")
            return 1
        validate_password_strength(password, normalized)

        from app.core.database import engine
        from app.models import User
        from app.services.auth import utc_now

        with Session(engine) as db, db.begin():
            if db.scalar(text("SELECT current_database()")) != "govreach":
                print("Refused. Unexpected database.")
                return 1
            if db.scalar(select(User.id).where(User.email_normalized == normalized)) is not None:
                print("This local account already exists. No account was changed.")
                return 1
            db.add(User(email=email, email_normalized=normalized, password_hash=hash_password(password),
                        email_verified_at=utc_now()))
    except (ValueError, SQLAlchemyError):
        print("Could not create the local account. Check the email, migrations and database configuration.")
        return 1
    print("Local account created. Sign in and create a business in the UI.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
