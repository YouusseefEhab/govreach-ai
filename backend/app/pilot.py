"""Explicit entry point for the private template's API, migration job and mail worker."""

import os


def main():
    if os.environ.get("APP_ENV") != "pilot":
        raise SystemExit("Pilot process requires APP_ENV=pilot in the process environment")

    from app.core.config import settings

    if settings.app_env != "pilot":
        raise SystemExit("Pilot requires settings loaded in pilot mode")
    if settings.pilot_process == "api":
        import uvicorn

        uvicorn.run("app.main:app", host="0.0.0.0", port=8000, workers=1, proxy_headers=False, access_log=False)
        return
    if settings.pilot_process == "mail":
        from app.mail_worker import run

        run()
        return

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    from app.core.database import engine, grant_pilot_audit_privileges, grant_pilot_mail_privileges, verify_pilot_database

    try:
        with engine.begin() as connection:
            verify_pilot_database(connection, process="migrate", require_head=False)
            # Serialize the one-shot job and bound the wait for a competing job.
            if not connection.scalar(text("SELECT pg_try_advisory_xact_lock(2070404)")):
                raise RuntimeError("Another pilot migration is running")
            config = Config("alembic.ini")
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            connection.execute(text(
                "REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM marketpilot_runtime"
            ))
            connection.execute(text(
                "REVOKE DELETE ON public.generation_quota_state, public.generation_reservations FROM marketpilot_runtime"
            ))
            connection.execute(text(
                "REVOKE DELETE ON public.creative_quota_state, public.creative_reservations, public.creative_objects "
                "FROM marketpilot_runtime"
            ))
            grant_pilot_mail_privileges(connection)
            grant_pilot_audit_privileges(connection)
            verify_pilot_database(connection, process="migrate", require_head=True)
    except SQLAlchemyError:
        raise SystemExit("Pilot migration failed. Check the isolated database and schema.") from None


if __name__ == "__main__":
    main()
