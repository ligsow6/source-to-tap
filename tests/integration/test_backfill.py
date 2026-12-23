import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import psycopg

from source_to_tap.ingestion import backfill, raw
from source_to_tap.ingestion.hubeau import HubeauClient

FIXTURES = Path(__file__).parents[1] / "fixtures" / "hubeau"
START, END = date(2025, 1, 1), date(2025, 1, 31)


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> HubeauClient:
    return HubeauClient(transport=httpx.MockTransport(handler), sleep=lambda _: None)


def sample(name: str) -> dict[str, Any]:
    data = json.loads((FIXTURES / f"{name}.json").read_text())["data"]
    return {"count": len(data), "data": data}


def test_load_analyses_stores_the_request_sent(conn: psycopg.Connection) -> None:
    body = sample("resultats_dis")
    with make_client(lambda _: httpx.Response(200, json=body)) as client:
        for _ in range(2):
            backfill.load_analyses(conn, client, raw.DIS_RESULTS, "33", START, END, uuid4())

    stored = conn.execute(
        "SELECT request_params, count(*) FROM raw.dis_results GROUP BY request_params"
    ).fetchall()
    params = {
        "code_departement": "33",
        "date_min_prelevement": "2025-01-01",
        "date_max_prelevement": "2025-01-31",
    }
    assert stored == [(params, body["count"])]


def test_load_reference_looks_up_the_networks_of_the_department(conn: psycopg.Connection) -> None:
    row = sample("resultats_dis")["data"][0]
    networks = [f"{i:09}" for i in range(25)]
    rows = [
        {**row, "code_prelevement": "a", "reseaux": [{"code": c} for c in networks]},
        {**row, "code_prelevement": "b", "reseaux": [{"code": networks[0]}]},
        {**row, "code_prelevement": "c", "reseaux": None},
        {**row, "code_prelevement": "d", "code_departement": "40", "reseaux": [{"code": "x"}]},
    ]
    raw.upsert(conn, raw.DIS_RESULTS, rows, {}, uuid4())
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"count": 0, "data": []})

    with make_client(handler) as client:
        backfill.load_reference(conn, client, "33", uuid4())

    asked = [r.url.params["code_reseau"] for r in requests if "code_reseau" in r.url.params]
    assert asked == [",".join(networks[:20]), ",".join(networks[20:])]
