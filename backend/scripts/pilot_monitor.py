"""Read private pilot aggregates or a bounded security audit from an explicit loopback target."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

import psycopg

from app.core.recovery_guard import HOLD_PREFIX, HOLD_QUERY, PILOT_SCHEMA_REVISION
from scripts.pilot_recovery import PILOT, Target, external_path, verify_identity


def backup_age(receipt, now: datetime, system_id: str) -> int | None:
    if not isinstance(receipt, dict):
        return None
    try:
        snapshot = datetime.fromisoformat(receipt["snapshot_utc"])
        if (receipt["source_system_id"] != system_id or receipt["revision"] != PILOT_SCHEMA_REVISION
                or not re.fullmatch(r"[0-9a-f]{64}", receipt["sha256"])
                or snapshot.utcoffset() is None or snapshot > now):
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return int((now - snapshot).total_seconds())


def read_receipt(path: Path | None):
    if path is None:
        return None
    with external_path(path).open("rb") as stream:
        content = stream.read(16385)
    return json.loads(content) if len(content) <= 16384 else None


def summary(connection, receipt, system_id: str) -> dict:
    marker = connection.execute(HOLD_QUERY).fetchone()[0]
    if isinstance(marker, str) and marker.startswith(HOLD_PREFIX):
        return {"status": "alert", "database": "recovery_hold"}
    revisions = connection.execute("SELECT version_num FROM public.alembic_version").fetchall()
    if revisions != [(PILOT_SCHEMA_REVISION,)]:
        return {"status": "alert", "database": "revision_mismatch"}

    now = connection.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
    hour_ago = now - timedelta(hours=1)
    oldest_due, oldest_pending, failed, ambiguous = connection.execute("""
        SELECT min(next_attempt_at) FILTER (WHERE status = 'queued' AND next_attempt_at <= %s AND expires_at > %s),
               min(created_at) FILTER (WHERE status IN ('queued', 'sending', 'dispatching') AND expires_at > %s),
               count(status) FILTER (WHERE status = 'failed' AND updated_at >= %s),
               count(status) FILTER (WHERE status = 'ambiguous' OR ambiguous_at IS NOT NULL
                                     OR (status = 'dispatching' AND lease_expires_at <= %s))
        FROM public.account_mail_outbox
        WHERE status IN ('queued', 'sending', 'failed', 'ambiguous', 'dispatching') OR ambiguous_at IS NOT NULL
    """, (now, now, now, hour_ago, now)).fetchone()
    unresolved, overdue = connection.execute("""
        SELECT count(review_after), count(review_after) FILTER (WHERE review_after <= %s)
        FROM public.generation_reservations WHERE released_at IS NULL
    """, (now,)).fetchone()
    auth_denials, quota_denials = connection.execute("""
        SELECT count(action) FILTER (WHERE action = 'auth_rate_limit'),
               count(action) FILTER (WHERE action = 'generation_quota')
        FROM public.security_audit_events
        WHERE occurred_at >= %s AND outcome = 'denied' AND action IN ('auth_rate_limit', 'generation_quota')
    """, (hour_ago,)).fetchone()
    due_age = max(0, int((now - oldest_due).total_seconds())) if oldest_due is not None else 0
    pending_age = max(0, int((now - oldest_pending).total_seconds())) if oldest_pending is not None else 0
    age = backup_age(receipt, now, system_id)
    alerts = [
        name for triggered, name in (
            (pending_age >= 300 or due_age >= 300, "mail_backlog"), (failed > 0, "mail_failure"),
            (ambiguous > 0, "mail_ambiguous"), (overdue > 0, "generation_unresolved"),
            (quota_denials > 0, "generation_quota"), (auth_denials >= 10, "auth_rate_limit"),
            (age is None, "backup_unknown"), (age is not None and age >= 3600, "backup_stale"),
        ) if triggered
    ]
    return {
        "status": "alert" if alerts else "healthy", "database": "ready", "alerts": alerts,
        "mail_due_age_seconds": due_age, "mail_pending_age_seconds": pending_age,
        "mail_failed_last_hour": failed, "mail_ambiguous": ambiguous,
        "generation_unresolved": unresolved, "generation_overdue": overdue,
        "generation_denied_last_hour": quota_denials, "auth_rate_denied_last_hour": auth_denials,
        "backup_age_seconds": age,
    }


def read_audit(connection, limit: int) -> list[dict]:
    if not 1 <= limit <= 200:
        raise ValueError("Invalid audit limit")
    columns = ("occurred_at", "action", "outcome", "actor_user_id", "business_id")
    rows = connection.execute("""
        SELECT occurred_at, action, outcome, actor_user_id, business_id
        FROM public.security_audit_events ORDER BY occurred_at DESC, id DESC LIMIT %s
    """, (limit,))
    return [dict(zip(columns, row)) for row in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--system-id", required=True)
    parser.add_argument("--passfile", type=Path, required=True)
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--backup-receipt", type=Path)
    view.add_argument("--audit-limit", type=int)
    args = parser.parse_args()
    try:
        target = Target(PILOT, args.port, args.user, args.system_id, args.passfile)
        with target.connect() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            connection.execute("SET LOCAL statement_timeout = '1500ms'")
            if not connection.execute("SELECT pg_has_role(current_user, 'marketpilot_observer', 'USAGE')").fetchone()[0]:
                raise ValueError("Monitoring role required")
            verify_identity(connection, target)
            if args.audit_limit is None:
                try:
                    receipt = read_receipt(args.backup_receipt)
                except (OSError, ValueError):
                    receipt = None
                report = summary(connection, receipt, target.system_id)
            else:
                report = {"events": read_audit(connection, args.audit_limit)}
    except (OSError, ValueError, psycopg.Error):
        report = {"status": "unknown", "database": "unverified"}
    print(json.dumps(report, default=str, sort_keys=True))
    raise SystemExit(1 if report.get("status") in ("alert", "unknown") else 0)


if __name__ == "__main__":
    main()
