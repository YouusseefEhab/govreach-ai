
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import PILOT_DATABASE, PILOT_ROLES, PILOT_SCHEMA_REVISION, settings


engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    **({"hide_parameters": True, "connect_args": {"connect_timeout": 5, "options": "-csearch_path=public"}}
       if settings.app_env == "pilot" else {}),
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
    if process == "api" and connection.scalar(text(
        "SELECT has_database_privilege(current_database(), 'CREATE,TEMP') OR "
        "has_table_privilege('public.alembic_version', 'INSERT,UPDATE,DELETE,TRUNCATE') OR "
        "has_table_privilege('public.generation_quota_state', 'DELETE,TRUNCATE') OR "
        "has_table_privilege('public.generation_reservations', 'DELETE,TRUNCATE')"
    )):
        raise RuntimeError("Pilot PostgreSQL runtime has unsafe privileges")
