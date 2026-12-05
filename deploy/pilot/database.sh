#!/bin/sh
set -eu

pilot_read_password() {
    value=$(cat "$1") || return 1
    lower=$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')
    case "$lower" in
        *govreach*|*placeholder*|*change-me*|*replace-*) return 1 ;;
    esac
    [ "${#value}" -ge 32 ] && [ "${#value}" -le 128 ] || return 1
    case "$value" in
        *[!A-Za-z0-9_-]*) return 1 ;;
    esac
    printf '%s' "$value"
}

pilot_bootstrap=$(pilot_read_password /run/secrets/database_bootstrap_password) &&
pilot_migrator=$(pilot_read_password /run/secrets/database_migrator_password) &&
pilot_runtime=$(pilot_read_password /run/secrets/database_runtime_password) &&
pilot_mail=$(pilot_read_password /run/secrets/database_mail_password) &&
[ "$pilot_bootstrap" != "$pilot_migrator" ] &&
[ "$pilot_bootstrap" != "$pilot_runtime" ] &&
[ "$pilot_bootstrap" != "$pilot_mail" ] &&
[ "$pilot_migrator" != "$pilot_runtime" ] &&
[ "$pilot_migrator" != "$pilot_mail" ] &&
[ "$pilot_runtime" != "$pilot_mail" ] || {
    echo 'Pilot PostgreSQL requires four distinct operator-provided password files.' >&2
    exit 1
}

if [ "${1:-}" = start ]; then
    unset pilot_bootstrap pilot_migrator pilot_runtime pilot_mail
    exec docker-entrypoint.sh postgres
fi

pilot_create_mail_role() {
    PILOT_MAIL_ROLE_PASSWORD="$pilot_mail" psql -X -v ON_ERROR_STOP=1 --username marketpilot_bootstrap --dbname marketpilot_pilot <<'SQL'
\getenv mail_password PILOT_MAIL_ROLE_PASSWORD
BEGIN;
SELECT pg_advisory_xact_lock(2070405);
SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'marketpilot_mail') AS create_mail_role \gset
\if :create_mail_role
CREATE ROLE marketpilot_mail LOGIN PASSWORD :'mail_password';
\endif
GRANT CONNECT ON DATABASE marketpilot_pilot TO marketpilot_mail;
GRANT USAGE ON SCHEMA public TO marketpilot_mail;
COMMIT;
SQL
}

if [ "${1:-}" = mail-role ]; then
    pilot_create_mail_role
    exit 0
fi

# Invoked by the official PostgreSQL entry point on a fresh pilot volume.
PILOT_RUNTIME_PASSWORD="$pilot_runtime" PILOT_MIGRATOR_PASSWORD="$pilot_migrator" \
    psql -X -v ON_ERROR_STOP=1 --username marketpilot_bootstrap --dbname marketpilot_pilot <<'SQL'
\getenv runtime_password PILOT_RUNTIME_PASSWORD
\getenv migrator_password PILOT_MIGRATOR_PASSWORD
CREATE ROLE marketpilot_migrator LOGIN PASSWORD :'migrator_password';
CREATE ROLE marketpilot_runtime LOGIN PASSWORD :'runtime_password';
REVOKE ALL ON DATABASE marketpilot_pilot FROM PUBLIC;
GRANT CONNECT ON DATABASE marketpilot_pilot TO marketpilot_migrator, marketpilot_runtime;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO marketpilot_migrator;
GRANT USAGE ON SCHEMA public TO marketpilot_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE marketpilot_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO marketpilot_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE marketpilot_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO marketpilot_runtime;
SQL
pilot_create_mail_role
unset pilot_bootstrap pilot_migrator pilot_runtime pilot_mail
