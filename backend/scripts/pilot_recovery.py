"""Offline pilot operations. This CLI does not load application settings or dotenv."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import psycopg
from psycopg import sql

from app.core.recovery_guard import HOLD_PREFIX, HOLD_QUERY, PILOT_SCHEMA_REVISION
from scripts.pilot_retention import prune_batch


ROOT = Path(__file__).resolve().parents[2]
PILOT = "marketpilot_pilot"
REHEARSAL = "marketpilot_restore_rehearsal"
DISPOSABLE_MARKER = "marketpilot-disposable-restore-target"
REVISION = PILOT_SCHEMA_REVISION
MAX_ARCHIVE = 256 * 1024 * 1024
TOOL_TIMEOUT = 3600
TABLES = (
    "alembic_version", "users", "businesses", "memberships", "campaigns", "generated_contents",
    "auth_sessions", "account_action_tokens", "account_mail_outbox", "auth_rate_limit_buckets",
    "generation_quota_state", "generation_reservations", "security_audit_events",
    "creative_plans", "creative_objects", "creative_assets", "creative_jobs", "creative_job_inputs",
    "creative_variants", "creative_review_events", "creative_revision_links", "creative_quota_state", "creative_reservations",
    "creative_container_attempts",
)
FOREIGN_KEYS = {
    ("memberships", "business_id", "businesses", "id", "r"),
    ("memberships", "user_id", "users", "id", "r"),
    ("campaigns", "business_id", "businesses", "id", "a"),
    ("generated_contents", "campaign_id", "campaigns", "id", "c"),
    ("auth_sessions", "user_id", "users", "id", "c"),
    ("account_action_tokens", "user_id", "users", "id", "c"),
    ("account_mail_outbox", "token_digest", "account_action_tokens", "digest", "c"),
    ("creative_container_attempts", "reservation_id", "creative_reservations", "id", "a"),
}


def external_path(path: Path) -> Path:
    resolved = path.resolve()
    if resolved.is_relative_to(ROOT):
        raise ValueError("Operator files must be outside the repository")
    return resolved


@dataclass(frozen=True)
class Target:
    database: str
    port: int
    user: str
    system_id: str
    passfile: Path

    def __post_init__(self):
        if (self.database not in (PILOT, REHEARSAL) or not 1 <= self.port <= 65535
                or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", self.user)
                or not re.fullmatch(r"[0-9]{1,20}", self.system_id)):
            raise ValueError("An explicit pilot target identity is required")
        object.__setattr__(self, "passfile", external_path(self.passfile))
        if not self.passfile.is_file():
            raise ValueError("An external PostgreSQL password file is required")

    def environment(self):
        # Do not allow inherited libpq service, database, routing or password settings.
        return {key: value for key, value in os.environ.items() if not key.upper().startswith("PG")} | {
            "PGHOST": "127.0.0.1", "PGPORT": str(self.port), "PGUSER": self.user,
            "PGDATABASE": self.database, "PGPASSFILE": str(self.passfile),
            "PGSSLMODE": "disable", "PGCONNECT_TIMEOUT": "5", "PGOPTIONS": "-c search_path=pg_catalog,public",
        }

    def connect(self):
        if any(name.upper() in {"PGSERVICE", "PGSERVICEFILE", "PGPASSWORD"} for name in os.environ):
            raise ValueError("Clear inherited libpq service and password settings before recovery")
        # Explicit connection parameters keep the Python connection on the reviewed target.
        return psycopg.connect(
            host="127.0.0.1", hostaddr="127.0.0.1", port=self.port, user=self.user, dbname=self.database,
            passfile=str(self.passfile), sslmode="disable", gssencmode="disable",
            connect_timeout=5, options="-c search_path=pg_catalog,public", autocommit=True,
        )


def verify_identity(connection, target: Target) -> None:
    database, user, cluster, version = connection.execute("""
        SELECT current_database(), current_user, system_identifier::text,
               current_setting('server_version_num')::integer FROM pg_control_system()
    """).fetchone()
    if (database, user, cluster) != (target.database, target.user, target.system_id) or not 160000 <= version < 170000:
        raise ValueError("PostgreSQL database, role, cluster or major version did not match")


def inventory(connection) -> dict:
    actual = {name for name, in connection.execute("""
        SELECT relname FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace
        WHERE nspname = 'public' AND relkind = 'r'
    """)}
    if not set(TABLES) <= actual:
        raise ValueError("Required pilot tables are missing")
    if connection.execute("SELECT version_num FROM public.alembic_version").fetchall() != [(REVISION,)]:
        raise ValueError("Backup schema does not match the reviewed Alembic revision")
    view = connection.execute("""
        SELECT 1 FROM pg_class JOIN pg_namespace ON pg_namespace.oid = relnamespace
        WHERE nspname = 'public' AND relname = 'account_mail_eligible'
          AND relkind = 'v' AND reloptions @> ARRAY['security_barrier=true']
    """).fetchone()
    if view is None:
        raise ValueError("Required restricted mail view is missing")
    foreign_keys = set(connection.execute("""
        SELECT child.relname, child_column.attname, parent.relname, parent_column.attname, confdeltype
        FROM pg_constraint AS con
        JOIN pg_class AS child ON child.oid = conrelid
        JOIN pg_class AS parent ON parent.oid = confrelid
        JOIN pg_namespace AS child_schema ON child_schema.oid = child.relnamespace
        JOIN pg_namespace AS parent_schema ON parent_schema.oid = parent.relnamespace
        JOIN pg_attribute AS child_column ON child_column.attrelid = child.oid AND child_column.attnum = conkey[1]
        JOIN pg_attribute AS parent_column ON parent_column.attrelid = parent.oid AND parent_column.attnum = confkey[1]
        WHERE contype = 'f' AND convalidated AND cardinality(conkey) = 1
          AND child_schema.nspname = 'public' AND parent_schema.nspname = 'public'
    """).fetchall())
    if not FOREIGN_KEYS <= foreign_keys:
        raise ValueError("Expected validated pilot foreign keys are missing")
    states = connection.execute("SELECT id, spent_microusd, policy_digest FROM public.generation_quota_state").fetchall()
    count, total, unresolved, healthy = connection.execute("""
        SELECT count(*), coalesce(sum(charge_microusd), 0),
               count(*) FILTER (WHERE released_at IS NULL),
               coalesce(bool_and(charge_microusd > 0 AND review_after >= reserved_at
                   AND (released_at IS NULL OR released_at >= reserved_at)
                   AND window_start = date_trunc('day', reserved_at, 'UTC')), true)
        FROM public.generation_reservations
    """).fetchone()
    if len(states) != 1 or states[0][:2] != (1, total) or not healthy:
        raise ValueError("Generation ledger counter or reservation history is inconsistent")
    policy = states[0][2]
    if (policy is None and count) or (policy is not None and not re.fullmatch(r"[0-9a-f]{64}", policy)):
        raise ValueError("Generation policy fingerprint is invalid")
    rows = {
        name: connection.execute(sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(name))).fetchone()[0]
        for name in TABLES
    }
    return {"revision": REVISION, "rows": rows, "spent_microusd": int(total), "unresolved_reservations": unresolved}


def pg_command(tool, target, *arguments):
    return [tool, "--no-password", *arguments]


def openssl_command(*arguments):
    return ["openssl", *arguments]


def run_tool(command, **kwargs):
    result = subprocess.run(command, stderr=subprocess.DEVNULL, timeout=TOOL_TIMEOUT, **kwargs)
    if result.returncode:
        raise ValueError("An archive tool rejected the input or could not complete")
    return result


def backup(target: Target, archive: Path, recipient: Path) -> dict:
    if target.database != PILOT:
        raise ValueError("Archive source must be the dedicated pilot database")
    archive, recipient = external_path(archive), external_path(recipient)
    if not archive.name.endswith(".cms.backup") or archive.exists():
        raise ValueError("Use a new external .cms.backup destination")
    temporary = None
    try:
        with target.connect() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            verify_identity(connection, target)
            if (connection.execute(HOLD_QUERY).fetchone()[0] or "").startswith(HOLD_PREFIX):
                raise ValueError("Recovery-held databases cannot produce regular pilot backups")
            report = inventory(connection)
            report["snapshot_utc"] = connection.execute("SELECT transaction_timestamp()").fetchone()[0].isoformat()
            snapshot = connection.execute("SELECT pg_export_snapshot()").fetchone()[0]
            with tempfile.NamedTemporaryFile(dir=archive.parent, suffix=".cms.backup", delete=False) as encrypted:
                temporary = Path(encrypted.name)
                with subprocess.Popen(pg_command("pg_dump", target, "--format=custom", "--no-privileges",
                                                 "--snapshot", snapshot),
                                      env=target.environment(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as dump:
                    try:
                        run_tool(openssl_command("cms", "-encrypt", "-binary", "-aes-256-gcm", "-stream",
                                                  "-outform", "DER", "-recip", str(recipient),
                                                  "-keyopt", "rsa_padding_mode:oaep", "-keyopt", "rsa_oaep_md:sha256"),
                                 stdin=dump.stdout, stdout=encrypted)
                        if dump.wait(timeout=TOOL_TIMEOUT):
                            raise ValueError("PostgreSQL did not complete the backup")
                    finally:
                        if dump.poll() is None:
                            dump.kill()
                            dump.wait()
                encrypted.flush()
                os.fsync(encrypted.fileno())
        if not 0 < temporary.stat().st_size <= MAX_ARCHIVE:
            raise ValueError("Archive is empty or outside the supported in-memory rehearsal size")
        with temporary.open("rb") as encrypted:
            digest = sha256(encrypted.read()).hexdigest()
        # Atomically publish a complete ciphertext file without overwriting an existing archive.
        os.link(temporary, archive)
        if os.name == "posix":
            directory = os.open(archive.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return {**report, "sha256": digest, "source_system_id": target.system_id}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_archive(archive: Path, digest: str, recipient: Path, key: Path) -> bytes:
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("An independently verified archive SHA-256 is required")
    with external_path(archive).open("rb") as file:
        encrypted = file.read(MAX_ARCHIVE + 1)
    if (not 0 < len(encrypted) <= MAX_ARCHIVE or not compare_digest(sha256(encrypted).hexdigest(), digest)):
        raise ValueError("Encrypted archive size or integrity verification failed")
    # A streaming decrypt can emit bytes before checking its authentication tag.
    # Keep the plaintext in memory and require OpenSSL success before doing anything with it.
    clear = run_tool(openssl_command("cms", "-decrypt", "-binary", "-inform", "DER", "-recip",
                                     str(external_path(recipient)), "-inkey", str(external_path(key))),
                     input=encrypted, stdout=subprocess.PIPE).stdout
    if not clear.startswith(b"PGDMP"):
        raise ValueError("Archive payload is not a custom PostgreSQL dump")
    return clear


def establish_hold(connection, target: Target, digest: str) -> None:
    verify_identity(connection, target)
    if not connection.execute("SELECT pg_try_advisory_lock(2070406)").fetchone()[0]:
        raise ValueError("Another recovery operation is in progress")
    databases = {name for name, in connection.execute("SELECT datname FROM pg_database")}
    if (databases != {REHEARSAL, "postgres", "template0", "template1"}
            or connection.execute(HOLD_QUERY).fetchone()[0] != DISPOSABLE_MARKER
            or connection.execute("SELECT 1 FROM pg_stat_activity WHERE datname = current_database() "
                                  "AND pid <> pg_backend_pid() LIMIT 1").fetchone()):
        raise ValueError("Restore requires a dedicated, marked disposable cluster with no other sessions")
    # User objects include tables, routines, custom types, and extensions.
    if connection.execute("""
        SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname NOT IN
            ('public','pg_catalog','information_schema','pg_toast'))
        OR EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = 'public'::regnamespace)
        OR EXISTS (SELECT 1 FROM pg_proc WHERE pronamespace = 'public'::regnamespace)
        OR EXISTS (SELECT 1 FROM pg_type WHERE typnamespace = 'public'::regnamespace)
        OR EXISTS (SELECT 1 FROM pg_extension WHERE extname <> 'plpgsql')
    """).fetchone()[0]:
        raise ValueError("Restore target is not empty")
    with connection.transaction():
        connection.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(target.database)))
        connection.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(
            sql.Identifier(target.database), sql.Literal(HOLD_PREFIX + digest),
        ))


def invalidate_credentials(connection) -> dict[str, int]:
    with connection.transaction():
        revoked = connection.execute("UPDATE public.auth_sessions SET revoked_at = now() WHERE revoked_at IS NULL").rowcount
        consumed = connection.execute(
            "UPDATE public.account_action_tokens SET consumed_at = now() WHERE consumed_at IS NULL",
        ).rowcount
        disabled = connection.execute("UPDATE public.users SET disabled_at = now() WHERE disabled_at IS NULL").rowcount
        held_mail = connection.execute("""
            UPDATE public.account_mail_outbox
            SET status = CASE WHEN status = 'dispatching' OR ambiguous_at IS NOT NULL THEN 'ambiguous' ELSE 'cancelled' END,
                ambiguous_at = CASE WHEN status = 'dispatching' THEN COALESCE(ambiguous_at, now()) ELSE ambiguous_at END,
                ciphertext = NULL, key_version = NULL, claim_id = NULL, lease_expires_at = NULL, updated_at = now()
            WHERE status IN ('queued', 'sending', 'dispatching')
        """).rowcount
        connection.execute("""
            INSERT INTO public.security_audit_events (id, action, outcome, occurred_at)
            VALUES (gen_random_uuid(), 'restore_invalidation', 'success', clock_timestamp())
        """)
        # PostgreSQL archives contain the catalog rather than the private volume.
        connection.execute("UPDATE public.creative_objects SET state = 'unverified' WHERE state = 'sealed'")
        connection.execute("""
            UPDATE public.creative_jobs SET
                state = CASE WHEN state = 'running' AND attempt > 0 THEN 'ambiguous' ELSE 'canceled' END,
                finished_at = clock_timestamp(), fence = NULL, lease_until = NULL
            WHERE state IN ('queued', 'running')
        """)
        # The global local-image slot may still represent a live process on the old host.
        held_images = connection.execute("""
            SELECT count(*) FROM public.creative_reservations
            WHERE local_image_profile_digest IS NOT NULL AND slot_at IS NOT NULL AND released_at IS NULL
        """).fetchone()[0]
    return {"revoked_sessions": revoked, "invalidated_links": consumed, "disabled_users": disabled,
            "held_mail": held_mail, "held_local_images": held_images}


def restore(target: Target, archive: Path, digest: str, source_system_id: str, recipient: Path, key: Path) -> dict:
    if (target.database != REHEARSAL or not re.fullmatch(r"[0-9]{1,20}", source_system_id)
            or target.system_id == source_system_id):
        raise ValueError("Restore must target a separate disposable PostgreSQL cluster")
    clear = read_archive(archive, digest, recipient, key)
    run_tool(pg_command("pg_restore", target, "--list"), input=clear, env=target.environment(), stdout=subprocess.DEVNULL)
    with target.connect() as connection:
        establish_hold(connection, target, digest)
        run_tool(pg_command("pg_restore", target, "--dbname", target.database,
                            "--single-transaction", "--exit-on-error", "--no-owner", "--no-privileges"),
                 input=clear, env=target.environment(), stdout=subprocess.DEVNULL)
        report = inventory(connection)
        return {**report, **invalidate_credentials(connection), "sha256": digest, "recovery_hold": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int, help="Explicit loopback PostgreSQL port")
    parser.add_argument("--user", required=True)
    parser.add_argument("--system-id", required=True)
    parser.add_argument("--passfile", required=True, type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    dump = actions.add_parser("backup")
    recovery = actions.add_parser("restore")
    for action in (dump, recovery):
        action.add_argument("--archive", required=True, type=Path)
        action.add_argument("--recipient-cert", required=True, type=Path)
    recovery.add_argument("--key", required=True, type=Path)
    recovery.add_argument("--sha256", required=True)
    recovery.add_argument("--source-system-id", required=True)
    retention = actions.add_parser("retain")
    retention.add_argument("--limit", type=int, default=250)
    args = parser.parse_args()
    try:
        target = Target(REHEARSAL if args.action == "restore" else PILOT, args.port, args.user,
                        args.system_id, args.passfile)
        if args.action == "backup":
            report = backup(target, args.archive, args.recipient_cert)
        elif args.action == "restore":
            report = restore(target, args.archive, args.sha256, args.source_system_id, args.recipient_cert, args.key)
        else:
            with target.connect() as connection:
                verify_identity(connection, target)
                if (connection.execute(HOLD_QUERY).fetchone()[0] or "").startswith(HOLD_PREFIX):
                    raise ValueError("Retention does not run on held databases")
                if connection.execute("SELECT version_num FROM public.alembic_version").fetchall() != [(REVISION,)]:
                    raise ValueError("Retention requires the reviewed Alembic revision")
                report = prune_batch(connection, args.limit)
        print(json.dumps(report, sort_keys=True))
    except ValueError as error:
        parser.exit(1, f"Operation refused. {error}\n")
    except (OSError, psycopg.Error, subprocess.TimeoutExpired):
        parser.exit(1, "Pilot operation failed. Check the isolated target and approved operator tools.\n")


if __name__ == "__main__":
    main()
