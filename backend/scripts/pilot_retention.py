"""Bounded PostgreSQL retention. The caller validates the pilot database identity."""

from datetime import timedelta


MAIL_AUDIT_DAYS = 30
AUTH_AUDIT_DAYS = 7
RATE_GRACE_SECONDS = 3600
MAX_BATCH = 1000


def prune_batch(connection, limit: int) -> dict[str, int]:
    if not 1 <= limit <= MAX_BATCH:
        raise ValueError("Batch limit must be between 1 and 1000")
    # Enter with an idle connection. Commit each operation separately so cleanup never
    # crosses the authentication lock order (user, token, session, then outbox).
    statements = (
        ("expired_mail", """
            WITH batch AS (
                SELECT id FROM account_mail_outbox
                WHERE (status IN ('queued', 'sending') AND expires_at <= %(now)s)
                   OR (status = 'dispatching' AND (expires_at <= %(now)s OR lease_expires_at <= %(now)s))
                ORDER BY expires_at, id LIMIT %(limit)s FOR UPDATE SKIP LOCKED
            )
            UPDATE account_mail_outbox AS job
            SET status = CASE WHEN job.status = 'dispatching' OR job.ambiguous_at IS NOT NULL
                              THEN 'ambiguous' ELSE 'expired' END,
                ambiguous_at = CASE WHEN job.status = 'dispatching' THEN COALESCE(job.ambiguous_at, %(now)s)
                                    ELSE job.ambiguous_at END,
                ciphertext = NULL, key_version = NULL, claim_id = NULL, lease_expires_at = NULL, updated_at = %(now)s
            FROM batch WHERE job.id = batch.id
        """),
        ("old_mail", """
            WITH batch AS (
                SELECT id FROM account_mail_outbox
                WHERE status IN ('sent', 'failed', 'expired', 'cancelled', 'suppressed')
                  AND ambiguous_at IS NULL AND updated_at <= %(mail_before)s AND expires_at <= %(mail_before)s
                ORDER BY updated_at, id LIMIT %(limit)s FOR UPDATE SKIP LOCKED
            )
            DELETE FROM account_mail_outbox AS job USING batch WHERE job.id = batch.id
        """),
        ("old_tokens", """
            WITH batch AS (
                SELECT token.digest FROM account_action_tokens AS token
                WHERE (token.expires_at <= %(auth_before)s OR token.consumed_at <= %(auth_before)s)
                  AND NOT EXISTS (SELECT 1 FROM account_mail_outbox AS job WHERE job.token_digest = token.digest)
                ORDER BY token.expires_at, token.digest LIMIT %(limit)s FOR UPDATE OF token SKIP LOCKED
            )
            DELETE FROM account_action_tokens AS token USING batch WHERE token.digest = batch.digest
        """),
        ("old_sessions", """
            WITH batch AS (
                SELECT id FROM auth_sessions
                WHERE revoked_at <= %(auth_before)s OR idle_expires_at <= %(auth_before)s
                   OR absolute_expires_at <= %(auth_before)s
                ORDER BY absolute_expires_at, id LIMIT %(limit)s FOR UPDATE SKIP LOCKED
            )
            DELETE FROM auth_sessions AS session USING batch WHERE session.id = batch.id
        """),
        ("old_rate_buckets", """
            WITH batch AS (
                SELECT key_digest FROM auth_rate_limit_buckets WHERE expires_at <= %(rate_before)s
                ORDER BY expires_at, key_digest LIMIT %(limit)s FOR UPDATE SKIP LOCKED
            )
            DELETE FROM auth_rate_limit_buckets AS bucket USING batch WHERE bucket.key_digest = batch.key_digest
        """),
    )
    with connection.transaction():
        now = connection.execute("SELECT pg_catalog.clock_timestamp()").fetchone()[0]
    parameters = {
        "now": now, "mail_before": now - timedelta(days=MAIL_AUDIT_DAYS),
        "auth_before": now - timedelta(days=AUTH_AUDIT_DAYS),
        "rate_before": int(now.timestamp()) - RATE_GRACE_SECONDS, "limit": limit,
    }
    counts = {}
    for operation, statement in statements:
        with connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '1s'")
            connection.execute("SET LOCAL statement_timeout = '15s'")
            counts[operation] = connection.execute(statement, parameters).rowcount
            if counts[operation]:
                connection.execute("""
                    INSERT INTO security_audit_events (id, action, outcome, occurred_at)
                    VALUES (gen_random_uuid(), 'retention_changed', 'success', clock_timestamp())
                """)
    return counts
