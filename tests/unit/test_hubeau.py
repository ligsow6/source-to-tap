import json
from collections.abc import Callable
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest

from source_to_tap.ingestion import hubeau
from source_to_tap.ingestion.hubeau import HubeauClient, HubeauError, TooManyResultsError

FIXTURES = Path(__file__).parents[1] / "fixtures" / "hubeau"

Handler = Callable[[httpx.Request], httpx.Response]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(handler: Handler, clock: FakeClock | None = None, **kwargs: Any) -> HubeauClient:
    clock = clock or FakeClock()
    transport = httpx.MockTransport(handler)
    return HubeauClient(transport=transport, sleep=clock.sleep, clock=clock, **kwargs)


def load(name: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return payload


def page(count: int, rows: int) -> httpx.Response:
    status = 200 if rows == count else 206
    return httpx.Response(status, json={"count": count, "data": [{"id": i} for i in range(rows)]})


def test_fetch_returns_rows_and_sends_filters() -> None:
    requests: list[httpx.Request] = []
    sample = load("resultats_dis")

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=sample)

    with make_client(handler) as client:
        rows = client.fetch(hubeau.DIS_RESULTS, code_departement="33")

    assert rows == sample["data"]
    assert requests[0].url.path == "/api/v1/qualite_eau_potable/resultats_dis"
    assert dict(requests[0].url.params) == {"code_departement": "33", "size": "20000"}


def test_unknown_filter_is_rejected_before_any_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    # num_departement is the groundwater spelling; the drinking water API would ignore it.
    with pytest.raises(ValueError, match="num_departement"):
        make_client(handler).fetch(hubeau.DIS_RESULTS, num_departement="33")


def test_fetch_refuses_more_rows_than_the_access_depth() -> None:
    with pytest.raises(TooManyResultsError):
        make_client(lambda _: page(20_001, 3)).fetch(hubeau.DIS_RESULTS, code_departement="33")


def test_fetch_detects_a_truncated_page() -> None:
    with pytest.raises(HubeauError, match="got 2 rows out of 5"):
        make_client(lambda _: page(5, 2)).fetch(hubeau.DIS_RESULTS, code_departement="33")


def test_fetch_period_splits_until_slices_fit() -> None:
    rows_per_day = 1_000

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        start = date.fromisoformat(params["date_min_prelevement"])
        end = date.fromisoformat(params["date_max_prelevement"])
        total = ((end - start).days + 1) * rows_per_day
        return page(total, min(total, int(params["size"])))

    start, end = date(2026, 1, 1), date(2026, 3, 31)
    slices = list(make_client(handler).fetch_period(hubeau.DIS_RESULTS, start, end))

    assert slices[0].start == start
    assert slices[-1].end == end
    for previous, current in pairwise(slices):
        assert current.start == previous.end + timedelta(days=1)
    assert all(len(s.rows) <= hubeau.MAX_ROWS for s in slices)
    assert sum(len(s.rows) for s in slices) == 90 * rows_per_day


def test_fetch_period_fails_when_one_day_is_too_large() -> None:
    day = date(2026, 1, 1)
    with pytest.raises(TooManyResultsError, match="in one day"):
        list(make_client(lambda _: page(20_001, 1)).fetch_period(hubeau.DIS_RESULTS, day, day))


def test_fetch_period_yields_an_empty_slice_without_data() -> None:
    day = date(1990, 1, 1)
    slices = list(make_client(lambda _: page(0, 0)).fetch_period(hubeau.DIS_RESULTS, day, day))
    assert [(s.start, s.end, s.rows) for s in slices] == [(day, day, [])]


def test_groundwater_period_keeps_samples_of_the_last_day_once() -> None:
    samples = [
        "2024-09-30T10:00:00Z",
        "2024-10-01T09:30:00Z",
        "2024-10-02T00:00:00Z",
        "2024-10-02T15:00:00Z",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        # Same behaviour as the live API: the end bound is midnight, included.
        params = request.url.params
        start = params["date_debut_prelevement"] + "T00:00:00Z"
        end = params["date_fin_prelevement"] + "T00:00:00Z"
        rows = [{"date_debut_prelevement": s} for s in samples if start <= s <= end]
        return httpx.Response(200, json={"count": len(rows), "data": rows[: int(params["size"])]})

    client = make_client(handler)
    endpoint = hubeau.GROUNDWATER_ANALYSES
    first = next(client.fetch_period(endpoint, date(2024, 9, 30), date(2024, 10, 1)))
    second = next(client.fetch_period(endpoint, date(2024, 10, 2), date(2024, 10, 2)))

    assert [r["date_debut_prelevement"] for r in first.rows] == samples[:2]
    assert [r["date_debut_prelevement"] for r in second.rows] == samples[2:]
    assert second.params == {
        "date_debut_prelevement": "2024-10-02",
        "date_fin_prelevement": "2024-10-03",
    }


def test_fetch_period_rejects_invalid_calls() -> None:
    client = make_client(lambda _: page(0, 0))
    with pytest.raises(ValueError, match="no date filter"):
        next(client.fetch_period(hubeau.COMMUNES_UDI, date(2026, 1, 1), date(2026, 1, 2)))
    with pytest.raises(ValueError, match="is after end"):
        next(client.fetch_period(hubeau.DIS_RESULTS, date(2026, 1, 2), date(2026, 1, 1)))


def test_retries_on_429_5xx_and_network_errors() -> None:
    clock = FakeClock()
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429)
        if attempts == 2:
            return httpx.Response(503)
        if attempts == 3:
            raise httpx.ConnectTimeout("timed out", request=request)
        return page(1, 1)

    assert make_client(handler, clock).count(hubeau.DIS_RESULTS) == 1
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_gives_up_after_max_retries() -> None:
    with pytest.raises(HubeauError, match="giving up after HTTP 503"):
        make_client(lambda _: httpx.Response(503), max_retries=2).count(hubeau.DIS_RESULTS)


def test_client_errors_are_not_retried() -> None:
    clock = FakeClock()
    with pytest.raises(HubeauError, match="HTTP 400: bad date"):
        make_client(lambda _: httpx.Response(400, text="bad date"), clock).count(hubeau.DIS_RESULTS)
    assert clock.sleeps == []


def test_requests_are_spaced_by_the_rate_limit() -> None:
    clock = FakeClock()
    client = make_client(lambda _: page(1, 1), clock, requests_per_second=5)
    for _ in range(3):
        client.count(hubeau.DIS_RESULTS)
    assert clock.sleeps == pytest.approx([0.2, 0.2])


def test_sample_shows_censored_results_reported_as_zero() -> None:
    """The numeric field cannot be trusted alone: "<0,03" comes with 0.0."""
    censored = [
        r for r in load("resultats_dis")["data"] if r["resultat_alphanumerique"].startswith("<")
    ]
    assert censored
    assert all(r["resultat_numerique"] == 0.0 for r in censored)


def test_sample_needs_the_analysis_place_in_the_natural_key() -> None:
    """pH is measured both on site (T) and in the laboratory (L) for one sample."""
    rows = load("resultats_dis")["data"]
    short = {(r["code_prelevement"], r["code_parametre_se"]) for r in rows}
    full = {(r["code_prelevement"], r["code_parametre_se"], r["code_lieu_analyse"]) for r in rows}
    assert len(short) < len(rows)
    assert len(full) == len(rows)


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("communes_udi", {"code_commune", "code_reseau", "annee"}),
        ("groundwater_stations", {"bss_id", "code_insee", "codes_masse_eau_edl"}),
        ("groundwater_analyses", {"bss_id", "code_param", "resultat", "code_remarque_analyse"}),
        ("river_analyses", {"code_station", "code_parametre", "resultat", "mnemo_remarque"}),
        ("abstraction_points", {"code_ouvrage", "code_bss_point_eau", "code_commune_insee"}),
        ("abstraction_volumes", {"code_ouvrage", "annee", "volume", "code_usage"}),
    ],
)
def test_samples_have_the_fields_we_rely_on(name: str, fields: set[str]) -> None:
    for row in load(name)["data"]:
        assert fields <= row.keys()
