"""Raw layer: Hub'Eau rows stored as received, one table per endpoint."""

import json
import logging
import os
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from source_to_tap.ingestion import hubeau
from source_to_tap.ingestion.hubeau import Endpoint, Row

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RawTable:
    name: str
    endpoint: Endpoint
    # Fields that identify a row in the source; see docs/data-sources.md.
    key: tuple[str, ...]


DIS_RESULTS = RawTable(
    "dis_results",
    hubeau.DIS_RESULTS,
    ("code_prelevement", "code_parametre_se", "code_lieu_analyse"),
)
COMMUNES_UDI = RawTable(
    "communes_udi",
    hubeau.COMMUNES_UDI,
    ("code_commune", "code_reseau", "annee", "nom_quartier"),
)
GROUNDWATER_STATIONS = RawTable("groundwater_stations", hubeau.GROUNDWATER_STATIONS, ("bss_id",))
GROUNDWATER_ANALYSES = RawTable(
    "groundwater_analyses",
    hubeau.GROUNDWATER_ANALYSES,
    (
        "bss_id",
        "date_debut_prelevement",
        "code_param",
        "code_fraction",
        "code_lieu_analyse",
        # Some samples were measured twice for the same parameter, with two methods.
        "code_methode",
    ),
)
RIVER_STATIONS = RawTable("river_stations", hubeau.RIVER_STATIONS, ("code_station",))
RIVER_ANALYSES = RawTable("river_analyses", hubeau.RIVER_ANALYSES, ("code_analyse",))
ABSTRACTION_POINTS = RawTable(
    "abstraction_points", hubeau.ABSTRACTION_POINTS, ("code_point_prelevement",)
)
ABSTRACTION_VOLUMES = RawTable(
    "abstraction_volumes", hubeau.ABSTRACTION_VOLUMES, ("code_ouvrage", "annee", "code_usage")
)

TABLES = (
    DIS_RESULTS,
    COMMUNES_UDI,
    GROUNDWATER_STATIONS,
    GROUNDWATER_ANALYSES,
    RIVER_STATIONS,
    RIVER_ANALYSES,
    ABSTRACTION_POINTS,
    ABSTRACTION_VOLUMES,
)


def connect() -> psycopg.Connection:
    """Connect with the same POSTGRES_* variables as docker-compose.yml."""
    return psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        port=os.environ.get("POSTGRES_PORT", "5433"),
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        dbname=os.environ["POSTGRES_DB"],
        # Each conn.transaction() block then commits on its own.
        autocommit=True,
    )


def create_tables(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute("CREATE SCHEMA IF NOT EXISTS raw")
        for table in TABLES:
            conn.execute(
                sql.SQL("""
                    CREATE TABLE IF NOT EXISTS {} (
                        natural_key text[] NOT NULL,
                        occurrence smallint NOT NULL,
                        payload jsonb NOT NULL,
                        source_endpoint text NOT NULL,
                        request_params jsonb NOT NULL,
                        batch_id uuid NOT NULL,
                        ingested_at timestamptz NOT NULL DEFAULT now(),
                        PRIMARY KEY (natural_key, occurrence)
                    )
                """).format(sql.Identifier("raw", table.name))
            )


def upsert(
    conn: psycopg.Connection,
    table: RawTable,
    rows: Sequence[Row],
    request_params: dict[str, str],
    batch_id: UUID,
) -> int:
    """Insert new rows, update the ones the source corrected, and return how many were written.

    Unchanged rows are left alone, so loading the same data again writes nothing.
    """
    if not rows:
        return 0
    query = sql.SQL("""
        INSERT INTO {} AS current
            (natural_key, occurrence, payload, source_endpoint, request_params, batch_id)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (natural_key, occurrence) DO UPDATE SET
            payload = excluded.payload,
            source_endpoint = excluded.source_endpoint,
            request_params = excluded.request_params,
            batch_id = excluded.batch_id,
            ingested_at = excluded.ingested_at
        WHERE current.payload IS DISTINCT FROM excluded.payload
    """).format(sql.Identifier("raw", table.name))
    params = Jsonb(request_params)
    with conn.transaction(), conn.cursor() as cursor:
        cursor.executemany(
            query,
            [
                (list(key), occurrence, Jsonb(row), table.endpoint.path, params, batch_id)
                for key, occurrence, row in _with_keys(table, rows)
            ],
        )
        return cursor.rowcount


def _with_keys(
    table: RawTable, rows: Sequence[Row]
) -> Iterator[tuple[tuple[str | None, ...], int, Row]]:
    """Yield each row with its natural key and its rank among the rows sharing that key.

    ADES publishes a few measures twice. The raw layer keeps every copy, so that row counts
    match the API, and leaves deduplication to dbt.
    """
    seen: Counter[tuple[str | None, ...]] = Counter()
    # Sorted so that ranks do not depend on the order of the response.
    for row in sorted(rows, key=lambda row: json.dumps(row, sort_keys=True)):
        key = tuple(None if row[field] is None else str(row[field]) for field in table.key)
        seen[key] += 1
        yield key, seen[key], row
    duplicates = len(rows) - len(seen)
    if duplicates:
        logger.warning("%s: %d rows repeat the key of another row", table.name, duplicates)
