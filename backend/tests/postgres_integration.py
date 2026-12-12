"""Connection and schema isolation for the opt-in PostgreSQL tests."""

from contextlib import contextmanager
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from scripts.isolated_database import TEST_DATABASE, TEST_URL_ENV, test_database_url, verify_test_connection


def postgres_test_url():
    try:
        return test_database_url()
    except ValueError as error:
        raise pytest.UsageError(str(error)) from None


def require_test_connection(connection, schema=None):
    try:
        verify_test_connection(connection, schema)
    except ValueError as error:
        raise pytest.UsageError(str(error)) from None


@contextmanager
def isolated_postgres_schema(*, retain=lambda: False):
    url = postgres_test_url()
    admin_engine = create_engine(url, hide_parameters=True)
    schema = f"marketpilot_it_{uuid4().hex}"
    try:
        with admin_engine.begin() as connection:
            require_test_connection(connection)
            connection.execute(CreateSchema(schema))
        try:
            # Alembic opens its own connections from this same schema-scoped URL.
            scoped_url = url.set(query={"options": f"-csearch_path={schema}"})
            engine = create_engine(scoped_url, hide_parameters=True)
            try:
                with engine.connect() as connection:
                    require_test_connection(connection, schema)
                yield scoped_url, engine
            finally:
                engine.dispose()
        finally:
            if retain():
                print(f"Retained disposable PostgreSQL evidence in {schema}")
            else:
                with admin_engine.begin() as connection:
                    require_test_connection(connection)
                    connection.execute(DropSchema(schema, cascade=True))
    finally:
        admin_engine.dispose()
