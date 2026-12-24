import os
from collections.abc import Iterator

import psycopg
import pytest

from source_to_tap.ingestion import raw

TEST_DATABASE = "source_to_tap_test"


@pytest.fixture(scope="session")
def test_database() -> Iterator[None]:
    """Point POSTGRES_DB to a separate database, so tests never touch ingested data."""
    with raw.connect() as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DATABASE,))
        if exists.fetchone() is None:
            conn.execute(f"CREATE DATABASE {TEST_DATABASE}")
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(os.environ, "POSTGRES_DB", TEST_DATABASE)
        yield


@pytest.fixture
def conn(test_database: None) -> Iterator[psycopg.Connection]:
    """Connection with empty raw tables; everything is rolled back after the test."""
    with raw.connect() as conn, conn.transaction(force_rollback=True):
        raw.create_tables(conn)
        yield conn
