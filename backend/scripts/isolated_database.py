"""Guard explicit disposable PostgreSQL targets used by tests and diagnostics."""

import os
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


TEST_DATABASE = "marketpilot_integration_test"
TEST_URL_ENV = "MARKETPILOT_TEST_DATABASE_URL"


def test_database_url():
    configured = os.environ.get(TEST_URL_ENV)
    if not configured or not configured.strip():
        raise ValueError(f"Set {TEST_URL_ENV} before running PostgreSQL verification.")
    try:
        url = make_url(configured)
    except (ArgumentError, ValueError):
        raise ValueError(f"{TEST_URL_ENV} is not a valid SQLAlchemy URL.") from None
    if (url.drivername != "postgresql+psycopg" or url.database != TEST_DATABASE
            or url.host not in {"127.0.0.1", "localhost", "::1"}
            or not url.username or not url.port or not 1 <= url.port <= 65535 or url.query):
        raise ValueError(
            f"{TEST_URL_ENV} must use postgresql+psycopg, a local host, "
            f"an explicit user and port, and database {TEST_DATABASE}, without query parameters."
        )
    return url


def verify_test_connection(connection, schema=None):
    database, current_schema = connection.execute(text("SELECT current_database(), current_schema()")).one()
    if database != TEST_DATABASE or (schema is not None and current_schema != schema):
        raise ValueError("PostgreSQL connection did not resolve to the expected test database and schema.")


@contextmanager
def diagnostic_connection():
    engine = create_engine(test_database_url(), hide_parameters=True, connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as connection:
            verify_test_connection(connection, "public")
            # End the verification transaction before the caller opens its rollback-only transaction.
            connection.rollback()
            yield connection
    finally:
        engine.dispose()
