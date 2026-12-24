"""Load the history of a department into the raw layer. Safe to rerun at any time."""

import argparse
import logging
from collections.abc import Iterator
from datetime import date
from itertools import batched
from uuid import UUID, uuid4

import psycopg

from source_to_tap.ingestion import raw
from source_to_tap.ingestion.hubeau import HubeauClient, Row
from source_to_tap.ingestion.raw import RawTable

logger = logging.getLogger(__name__)

# Tap water results start in 2016, so older upstream data has nothing to be compared with.
DEFAULT_START = date(2016, 1, 1)

# Name of the department filter of each endpoint read by sampling date.
ANALYSES = {
    raw.DIS_RESULTS: "code_departement",
    raw.GROUNDWATER_ANALYSES: "num_departement",
    raw.RIVER_ANALYSES: "code_departement",
}


def load_analyses(
    conn: psycopg.Connection,
    client: HubeauClient,
    table: RawTable,
    department: str,
    start: date,
    end: date,
    batch_id: UUID,
) -> None:
    """Load the samples taken between two dates (both included), one transaction per slice."""
    filters = {ANALYSES[table]: department}
    read = written = 0
    for piece in client.fetch_period(table.endpoint, start, end, **filters):
        written += raw.upsert(conn, table, piece.rows, piece.params, batch_id)
        read += len(piece.rows)
    logger.info("%s %s to %s: read=%d written=%d", table.name, start, end, read, written)


def load_reference(
    conn: psycopg.Connection, client: HubeauClient, department: str, batch_id: UUID
) -> None:
    """Load stations, abstraction and network links.

    Run it after the tap water results: they tell which networks to look up.
    """
    for table, filters in _reference_requests(conn, department):
        rows: list[Row] = client.fetch(table.endpoint, **filters)
        written = raw.upsert(conn, table, rows, filters, batch_id)
        logger.info("%s: read=%d written=%d", table.name, len(rows), written)


def _reference_requests(
    conn: psycopg.Connection, department: str
) -> Iterator[tuple[RawTable, dict[str, str]]]:
    yield raw.GROUNDWATER_STATIONS, {"num_departement": department}
    yield raw.RIVER_STATIONS, {"code_departement": department}
    yield raw.ABSTRACTION_POINTS, {"code_departement": department}
    # AEP is drinking water supply; all uses together exceed the size of one request.
    yield raw.ABSTRACTION_VOLUMES, {"code_departement": department, "code_usage": "AEP"}

    # communes_udi has no department filter.
    networks = conn.execute(
        """
        SELECT DISTINCT jsonb_path_query(payload, '$.reseaux[*].code') #>> '{}' AS code
        FROM raw.dis_results
        WHERE payload ->> 'code_departement' = %s
        ORDER BY code
        """,
        (department,),
    ).fetchall()
    for codes in batched((code for (code,) in networks), 20):  # at most 20 codes per request
        yield raw.COMMUNES_UDI, {"code_reseau": ",".join(codes)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--department", required=True, help="department code, e.g. 33")
    parser.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    batch_id = uuid4()
    logger.info("batch %s", batch_id)
    with raw.connect() as conn, HubeauClient() as client:
        raw.create_tables(conn)
        for table in ANALYSES:
            load_analyses(conn, client, table, args.department, args.start, args.end, batch_id)
        load_reference(conn, client, args.department, batch_id)


if __name__ == "__main__":
    main()
