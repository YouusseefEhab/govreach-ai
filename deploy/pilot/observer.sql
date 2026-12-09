-- Run once as the dedicated pilot DBA after the migration job, on a private administrative connection.
-- Invoke psql with -X --set ON_ERROR_STOP=1. This script creates no login.
BEGIN;
DO $$
BEGIN
    IF current_database() <> 'marketpilot_pilot'
       OR current_setting('server_version_num')::integer NOT BETWEEN 160000 AND 169999
       OR (SELECT array_agg(version_num) FROM public.alembic_version)
          IS DISTINCT FROM ARRAY['2ce1d2470fb9']::varchar[] THEN
        RAISE EXCEPTION 'Unexpected pilot monitoring target or revision';
    END IF;
END;
$$;

CREATE ROLE marketpilot_observer NOLOGIN;
GRANT CONNECT ON DATABASE marketpilot_pilot TO marketpilot_observer;
GRANT USAGE ON SCHEMA public TO marketpilot_observer;
GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO marketpilot_observer;
GRANT SELECT (version_num) ON public.alembic_version TO marketpilot_observer;
GRANT SELECT (status, created_at, next_attempt_at, expires_at, updated_at, ambiguous_at, lease_expires_at)
    ON public.account_mail_outbox TO marketpilot_observer;
GRANT SELECT (review_after, released_at) ON public.generation_reservations TO marketpilot_observer;
GRANT SELECT ON public.security_audit_events TO marketpilot_observer;
COMMIT;
