"""Connection and schema isolation for the opt-in PostgreSQL tests."""

from contextlib import contextmanager
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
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


def guarded_engine(url, verify, schema):
    kwargs = {"connect_args": {"connect_timeout": 5, "hostaddr": "127.0.0.1",
                              "options": f"-c search_path={schema} -c statement_timeout=5000"}} if verify else {}
    engine = create_engine(url, hide_parameters=True, **kwargs)
    if verify:
        @event.listens_for(engine, "engine_connect")
        def check_connection(connection):
            try:
                verify(connection, schema)
            finally:
                connection.rollback()  # End the read-only identity check before caller DDL/DML.
    return engine


@contextmanager
def isolated_postgres_schema(*, retain=lambda: False, preflight=None):
    url = postgres_test_url()
    if preflight is not None:
        preflight.check_target(url)
    verify = preflight.check_connection if preflight is not None else None
    admin_engine = guarded_engine(url, verify, "public")
    schema = f"marketpilot_it_{uuid4().hex}"
    try:
        with admin_engine.begin() as connection:
            require_test_connection(connection)
            connection.execute(CreateSchema(schema))
        try:
            # The protected migration fixture reuses this guarded connection.
            scoped_url = url.set(query={"options": f"-csearch_path={schema}"})
            engine = guarded_engine(scoped_url, verify, schema)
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
                if preflight is not None:
                    preflight.check_target(url)
                with admin_engine.begin() as connection:
                    require_test_connection(connection)
                    connection.execute(DropSchema(schema, cascade=True))
    finally:
        admin_engine.dispose()
