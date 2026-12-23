import json
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

from source_to_tap.ingestion import raw
from source_to_tap.ingestion.hubeau import Row

FIXTURES = Path(__file__).parents[1] / "fixtures" / "hubeau"
PARAMS = {"code_departement": "33"}


def sample(name: str) -> list[Row]:
    rows: list[Row] = json.loads((FIXTURES / f"{name}.json").read_text())["data"]
    return rows


def count(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) FROM raw.dis_results").fetchone()
    assert row is not None
    return int(row[0])


def test_create_tables_can_be_rerun(conn: psycopg.Connection) -> None:
    raw.upsert(conn, raw.DIS_RESULTS, sample("resultats_dis"), PARAMS, uuid4())

    raw.create_tables(conn)

    assert count(conn) == len(sample("resultats_dis"))


def test_upsert_keeps_payload_and_metadata(conn: psycopg.Connection) -> None:
    rows = sample("resultats_dis")
    batch_id = uuid4()

    written = raw.upsert(conn, raw.DIS_RESULTS, rows, PARAMS, batch_id)

    stored = conn.execute(
        "SELECT payload, source_endpoint, request_params, batch_id, ingested_at"
        " FROM raw.dis_results WHERE payload = %s",
        (json.dumps(rows[0]),),
    ).fetchone()
    assert written == count(conn) == len(rows)
    assert stored is not None
    assert stored[:4] == (rows[0], raw.DIS_RESULTS.endpoint.path, PARAMS, batch_id)
    assert stored[4] is not None


def test_loading_the_same_rows_twice_changes_nothing(conn: psycopg.Connection) -> None:
    rows = sample("resultats_dis")
    first = uuid4()
    raw.upsert(conn, raw.DIS_RESULTS, rows, PARAMS, first)

    written = raw.upsert(conn, raw.DIS_RESULTS, rows, PARAMS, uuid4())

    batches = conn.execute("SELECT DISTINCT batch_id FROM raw.dis_results").fetchall()
    assert written == 0
    assert count(conn) == len(rows)
    assert batches == [(first,)]


def test_corrected_row_replaces_the_previous_version(conn: psycopg.Connection) -> None:
    rows = sample("resultats_dis")
    raw.upsert(conn, raw.DIS_RESULTS, rows, PARAMS, uuid4())
    corrected = {**rows[0], "resultat_alphanumerique": "<0,5"}
    batch_id = uuid4()

    written = raw.upsert(conn, raw.DIS_RESULTS, [corrected, *rows[1:]], PARAMS, batch_id)

    updated: list[tuple[str, UUID]] = conn.execute(
        "SELECT payload ->> 'resultat_alphanumerique', batch_id"
        " FROM raw.dis_results WHERE batch_id = %s",
        (batch_id,),
    ).fetchall()
    assert written == 1
    assert count(conn) == len(rows)
    assert updated == [("<0,5", batch_id)]


def test_null_in_the_key_still_identifies_the_row(conn: psycopg.Connection) -> None:
    row = {**sample("resultats_dis")[0], "code_lieu_analyse": None}
    raw.upsert(conn, raw.DIS_RESULTS, [row], PARAMS, uuid4())

    assert raw.upsert(conn, raw.DIS_RESULTS, [row], PARAMS, uuid4()) == 0
    assert count(conn) == 1


def test_rows_sharing_a_key_are_all_kept(conn: psycopg.Connection) -> None:
    row = sample("resultats_dis")[0]
    rows = [row, {**row, "resultat_alphanumerique": "12"}, row]

    assert raw.upsert(conn, raw.DIS_RESULTS, rows, PARAMS, uuid4()) == 3
    # The API gives no guarantee on the order of ties.
    assert raw.upsert(conn, raw.DIS_RESULTS, rows[::-1], PARAMS, uuid4()) == 0
    assert count(conn) == 3


@pytest.mark.parametrize(
    ("table", "fixture"),
    [
        (raw.COMMUNES_UDI, "communes_udi"),
        (raw.GROUNDWATER_STATIONS, "groundwater_stations"),
        (raw.GROUNDWATER_ANALYSES, "groundwater_analyses"),
        (raw.RIVER_ANALYSES, "river_analyses"),
        (raw.ABSTRACTION_POINTS, "abstraction_points"),
        (raw.ABSTRACTION_VOLUMES, "abstraction_volumes"),
    ],
)
def test_every_source_loads_and_reloads(
    conn: psycopg.Connection, table: raw.RawTable, fixture: str
) -> None:
    rows = sample(fixture)

    assert raw.upsert(conn, table, rows, PARAMS, uuid4()) == len(rows)
    assert raw.upsert(conn, table, rows, PARAMS, uuid4()) == 0
