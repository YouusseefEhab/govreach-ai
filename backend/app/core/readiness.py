"""Read-only traffic admission probe."""

from sqlalchemy import inspect, text

from app.core.config import settings
from app.core.database import engine, verify_pilot_database
from app.core.mail_crypto import load_mail_keys
from app.core.recovery_guard import PILOT_SCHEMA_REVISION, require_released_database
from app.creative_local_image import verified_profile, verify_demo_database


def verify_readiness() -> None:
    with engine.connect() as connection, connection.begin():
        postgres = connection.dialect.name == "postgresql"
        if postgres:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            connection.execute(text("SET LOCAL statement_timeout = '1500ms'"))
        connection.execute(text("SELECT 1"))
        if settings.creative_image_backend == "local_fake":
            verified_profile(settings)
            verify_demo_database(connection)
        if settings.app_env == "pilot":
            verify_pilot_database(connection, process="api", require_head=True)
            load_mail_keys(settings.auth_mail_keyring_file, pilot=True)
            if not connection.scalar(text("""
                SELECT bool_and(has_table_privilege(relation, privilege))
                FROM (VALUES ('public.auth_rate_limit_buckets', 'SELECT'),
                             ('public.auth_rate_limit_buckets', 'INSERT'),
                             ('public.auth_rate_limit_buckets', 'UPDATE'),
                             ('public.account_mail_outbox', 'INSERT')) AS required(relation, privilege)
            """)):
                raise RuntimeError("Essential runtime privileges are unavailable")
        else:
            revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            if revisions != [PILOT_SCHEMA_REVISION]:
                raise RuntimeError("Schema revision mismatch")
            if postgres:
                require_released_database(connection)
        inspector = inspect(connection)
        if any(not inspector.has_table(table) for table in (
            "account_mail_outbox", "auth_rate_limit_buckets", "security_audit_events", "creative_jobs",
        )):
            raise RuntimeError("Essential runtime storage is unavailable")
        if connection.scalar(text("SELECT id FROM generation_quota_state WHERE id = 1")) != 1:
            raise RuntimeError("Generation quota storage is unavailable")
