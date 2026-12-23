"""Client for the Hub'Eau open data APIs (https://hubeau.eaufrance.fr)."""

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://hubeau.eaufrance.fr/api"

# Documented access depth (page * size) and largest page size of the endpoints below.
MAX_ROWS = 20_000

Row = dict[str, Any]


class HubeauError(Exception):
    """The API rejected a request, kept failing, or returned an inconsistent page."""


class TooManyResultsError(HubeauError):
    """A query matches more rows than the API lets us read."""


@dataclass(frozen=True)
class Endpoint:
    path: str
    # The API silently ignores unknown parameters and returns unfiltered data,
    # so a typo has to be caught on our side.
    filters: frozenset[str]
    date_from: str | None = None
    date_to: str | None = None
    # Set when date_to means midnight at the start of that day, which drops the
    # samples taken later on the last day. Holds the sampling date field.
    midnight_end_field: str | None = None


DIS_RESULTS = Endpoint(
    "v1/qualite_eau_potable/resultats_dis",
    frozenset({"code_departement", "code_commune", "code_reseau", "code_parametre"}),
    date_from="date_min_prelevement",
    date_to="date_max_prelevement",
)
COMMUNES_UDI = Endpoint(
    "v1/qualite_eau_potable/communes_udi",
    frozenset({"code_commune", "code_reseau", "annee"}),
)
GROUNDWATER_STATIONS = Endpoint(
    "v1/qualite_nappes/stations",
    frozenset({"num_departement", "code_commune", "bss_id"}),
)
GROUNDWATER_ANALYSES = Endpoint(
    "v1/qualite_nappes/analyses",
    frozenset({"num_departement", "code_insee_actuel", "bss_id", "code_param"}),
    date_from="date_debut_prelevement",
    date_to="date_fin_prelevement",
    midnight_end_field="date_debut_prelevement",
)
RIVER_STATIONS = Endpoint(
    "v2/qualite_rivieres/station_pc",
    frozenset({"code_departement", "code_commune", "code_station"}),
)
RIVER_ANALYSES = Endpoint(
    "v2/qualite_rivieres/analyse_pc",
    frozenset({"code_departement", "code_commune", "code_station", "code_parametre"}),
    date_from="date_debut_prelevement",
    date_to="date_fin_prelevement",
)
ABSTRACTION_POINTS = Endpoint(
    "v1/prelevements/referentiel/points_prelevement",
    frozenset({"code_departement", "code_commune_insee", "code_ouvrage"}),
)
ABSTRACTION_VOLUMES = Endpoint(
    "v1/prelevements/chroniques",
    frozenset({"code_departement", "code_commune_insee", "code_ouvrage", "annee", "code_usage"}),
)


@dataclass(frozen=True)
class Slice:
    start: date
    end: date
    rows: list[Row]
    params: dict[str, str]  # as sent to the API


class HubeauClient:
    def __init__(
        self,
        requests_per_second: float = 5,
        max_retries: int = 5,
        timeout: float = 120,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = httpx.Client(timeout=timeout, transport=transport)
        self._min_interval = 1 / requests_per_second
        self._max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._next_request_at = 0.0

    def __enter__(self) -> "HubeauClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self._http.close()

    def count(self, endpoint: Endpoint, **filters: str) -> int:
        total, _ = self._get(endpoint, filters, size=1)
        return total

    def fetch(self, endpoint: Endpoint, **filters: str) -> list[Row]:
        """Return every row matching the filters, in a single request.

        Reading one full page avoids paginating over results sorted by date only,
        where ties could be duplicated or skipped between pages.
        """
        total, rows = self._get(endpoint, filters, size=MAX_ROWS)
        if total > MAX_ROWS:
            raise TooManyResultsError(f"{endpoint.path} {filters}: {total} rows")
        if len(rows) != total:
            raise HubeauError(f"{endpoint.path} {filters}: got {len(rows)} rows out of {total}")
        return rows

    def fetch_period(
        self, endpoint: Endpoint, start: date, end: date, **filters: str
    ) -> Iterator[Slice]:
        """Yield all rows sampled between two dates (both included).

        The period is halved until each slice fits in one request.
        """
        if endpoint.date_from is None or endpoint.date_to is None:
            raise ValueError(f"{endpoint.path} has no date filter")
        if start > end:
            raise ValueError(f"start {start} is after end {end}")

        sampled_on = endpoint.midnight_end_field
        until = end + timedelta(days=1) if sampled_on else end
        dated = {
            **filters,
            endpoint.date_from: start.isoformat(),
            endpoint.date_to: until.isoformat(),
        }
        total = self.count(endpoint, **dated)
        if total <= MAX_ROWS:
            rows = self.fetch(endpoint, **dated) if total else []
            if sampled_on:
                # Samples dated exactly midnight of the extra day belong to the next slice.
                rows = [row for row in rows if row[sampled_on][:10] <= end.isoformat()]
            yield Slice(start, end, rows, dated)
        elif start == end:
            raise TooManyResultsError(f"{endpoint.path} {dated}: {total} rows in one day")
        else:
            middle = start + (end - start) // 2
            yield from self.fetch_period(endpoint, start, middle, **filters)
            yield from self.fetch_period(endpoint, middle + timedelta(days=1), end, **filters)

    def _get(self, endpoint: Endpoint, filters: dict[str, str], size: int) -> tuple[int, list[Row]]:
        unknown = filters.keys() - endpoint.filters - {endpoint.date_from, endpoint.date_to}
        if unknown:
            raise ValueError(f"unknown filters for {endpoint.path}: {sorted(unknown)}")

        started = self._clock()
        response = self._request(f"{BASE_URL}/{endpoint.path}", {**filters, "size": str(size)})
        payload = response.json()
        total, rows = payload["count"], payload["data"]
        logger.info(
            "GET %s params=%s size=%d rows=%d total=%d duration=%.2fs",
            endpoint.path,
            filters,
            size,
            len(rows),
            total,
            self._clock() - started,
        )
        return total, rows

    def _request(self, url: str, params: dict[str, str]) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            self._throttle()
            try:
                response = self._http.get(url, params=params)
            except httpx.TransportError as exc:
                failure = repr(exc)
            else:
                if response.is_success:  # 206 means "more rows than this page"
                    return response
                failure = f"HTTP {response.status_code}: {response.text[:300]}"
                if response.status_code != 429 and response.status_code < 500:
                    raise HubeauError(f"{url} {params}: {failure}")
            if attempt < self._max_retries:
                delay = 2.0**attempt
                logger.warning("retrying in %.0fs after %s", delay, failure)
                self._sleep(delay)
        raise HubeauError(f"{url} {params}: giving up after {failure}")

    def _throttle(self) -> None:
        wait = self._next_request_at - self._clock()
        if wait > 0:
            self._sleep(wait)
        self._next_request_at = max(self._clock(), self._next_request_at) + self._min_interval
