"""Run the opt-in local creative worker against an explicitly configured PostgreSQL database."""

from time import sleep

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.database import engine
from app.core.recovery_guard import PILOT_SCHEMA_REVISION, require_released_database
from app.creative_local_image import verified_profile, verify_demo_database
from app.creative_storage import LocalAssetStore, StorageError
from app.services.creative import cleanup_one, process_one


def main():
    if (settings.app_env != "development" or not settings.creative_demo_enabled or settings.auth_registration_enabled
            or settings.creative_storage_root is None or engine.dialect.name != "postgresql"):
        raise SystemExit("Creative worker requires the explicit development demo and PostgreSQL")
    try:
        store = LocalAssetStore(settings.creative_storage_root)
        with engine.connect() as connection:
            require_released_database(connection)
            if connection.scalars(text("SELECT version_num FROM alembic_version")).all() != [PILOT_SCHEMA_REVISION]:
                raise RuntimeError
            if settings.creative_image_backend == "local_fake":
                verified_profile(settings)
                verify_demo_database(connection)
        while True:
            worked = process_one(engine, store)
            cleaned = cleanup_one(engine, store)
            if not (worked or cleaned):
                sleep(0.5)
    except (RuntimeError, StorageError, SQLAlchemyError):
        raise SystemExit("Creative worker stopped. Check private storage, schema and recovery hold.") from None


if __name__ == "__main__":
    main()
