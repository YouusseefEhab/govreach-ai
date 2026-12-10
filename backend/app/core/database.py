
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import PILOT_DATABASE, PILOT_ROLES, PILOT_SCHEMA_REVISION, settings
from app.core.recovery_guard import require_released_database


_connect_args = {}
if settings.app_env == "pilot" or settings.creative_image_backend == "local_fake":
    _connect_args = {"connect_timeout": 5, "options": "-csearch_path=public"}
if settings.creative_image_backend == "local_fake":
    _connect_args.update(hostaddr="127.0.0.1", gssencmode="disable")

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    hide_parameters=True,
    connect_args=_connect_args,
)


SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def verify_pilot_database(connection, *, process, require_head):
    database, role, elevated, can_create = connection.execute(text(
        "SELECT current_database(), current_user, "
        "(SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR "
        "EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid) "
        "FROM pg_roles WHERE rolname = current_user), "
        "has_schema_privilege(current_user, 'public', 'CREATE')"
    )).one()
    if (database != PILOT_DATABASE or role != PILOT_ROLES[process]
            or elevated or can_create != (process == "migrate")):
        raise RuntimeError("Pilot PostgreSQL identity or privileges are invalid")
    if require_head:
        revisions = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
        if revisions != [PILOT_SCHEMA_REVISION]:
            raise RuntimeError("Pilot PostgreSQL revision does not match this release")
    if process in ("api", "mail"):
        require_released_database(connection)
    if process == "api" and connection.scalar(text(
        "SELECT has_database_privilege(current_database(), 'CREATE,TEMP') OR "
        "has_table_privilege('public.alembic_version', 'INSERT,UPDATE,DELETE,TRUNCATE') OR "
        "has_table_privilege('public.generation_quota_state', 'DELETE,TRUNCATE') OR "
        "has_table_privilege('public.generation_reservations', 'DELETE,TRUNCATE') OR "
        "has_table_privilege('public.creative_quota_state', 'DELETE,TRUNCATE') OR "
        "has_table_privilege('public.creative_reservations', 'DELETE,TRUNCATE') OR "
        "has_table_privilege('public.creative_objects', 'DELETE,TRUNCATE')"
    )):
        raise RuntimeError("Pilot PostgreSQL runtime has unsafe privileges")
    if process == "api" and not connection.scalar(text(
        "SELECT has_table_privilege('public.security_audit_events', 'INSERT') AND "
        "NOT has_table_privilege('public.security_audit_events', 'SELECT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') AND "
        "NOT has_any_column_privilege('public.security_audit_events', 'SELECT,UPDATE,REFERENCES')"
    )):
        raise RuntimeError("Pilot PostgreSQL runtime audit privileges are invalid")
    if process == "mail" and connection.scalar(text("""
        SELECT has_database_privilege(current_database(), 'CREATE,TEMP')
            OR EXISTS (
                SELECT FROM pg_class AS relation JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public' AND relation.relkind IN ('r', 'p', 'v', 'm', 'f')
                    AND relation.relname NOT IN ('account_mail_outbox', 'account_mail_eligible', 'alembic_version')
                    AND (has_table_privilege(relation.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                         OR has_any_column_privilege(relation.oid, 'SELECT,INSERT,UPDATE,REFERENCES'))
            )
            OR has_table_privilege('public.account_mail_outbox', 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
            OR EXISTS (
                SELECT FROM unnest(ARRAY['id', 'token_digest', 'purpose', 'expires_at', 'created_at']) AS col
                WHERE has_column_privilege('public.account_mail_outbox', col, 'UPDATE')
            )
            OR has_table_privilege('public.account_mail_eligible', 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
            OR has_table_privilege('public.alembic_version', 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
    """)):
        raise RuntimeError("Pilot PostgreSQL mail role has unsafe privileges")


def grant_pilot_mail_privileges(connection, *, runtime_role=PILOT_ROLES["api"], mail_role=PILOT_ROLES["mail"]):
    quote = connection.dialect.identifier_preparer.quote_identifier
    runtime, mail = quote(runtime_role), quote(mail_role)
    connection.execute(text(f"REVOKE ALL ON account_mail_eligible FROM {runtime}"))
    connection.execute(text(f"REVOKE DELETE ON account_mail_outbox FROM {runtime}"))
    connection.execute(text(f"GRANT SELECT ON account_mail_outbox, account_mail_eligible, alembic_version TO {mail}"))
    connection.execute(text(f"""
        GRANT UPDATE (status, attempts, next_attempt_at, claim_id, lease_expires_at, updated_at,
                      ambiguous_at, key_version, ciphertext) ON account_mail_outbox TO {mail}
    """))


def grant_pilot_audit_privileges(connection, *, runtime_role=PILOT_ROLES["api"]):
    runtime = connection.dialect.identifier_preparer.quote_identifier(runtime_role)
    connection.execute(text(f"REVOKE ALL ON public.security_audit_events FROM PUBLIC, {runtime}"))
    connection.execute(text(f"GRANT INSERT ON public.security_audit_events TO {runtime}"))
