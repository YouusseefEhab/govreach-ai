"""Pilot database markers shared with the offline recovery tools."""

from sqlalchemy import text


HOLD_PREFIX = "marketpilot-recovery-hold:"
PILOT_SCHEMA_REVISION = "63f0a8de2b17"
HOLD_QUERY = """
SELECT pg_catalog.shobj_description(oid, 'pg_database')
FROM pg_catalog.pg_database
WHERE datname = pg_catalog.current_database()
"""


def require_released_database(connection) -> None:
    marker = connection.scalar(text(HOLD_QUERY))
    if isinstance(marker, str) and marker.startswith(HOLD_PREFIX):
        raise RuntimeError("Pilot database is on recovery hold")
