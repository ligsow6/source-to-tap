"""Measure Hub'Eau volumes for Gironde and test the source-to-tap link.

Prints the figures quoted in docs/data-sources.md and docs/adr/0001-source-to-tap-link.md.
Calls the live API, takes about a minute: uv run python scripts/m1_feasibility.py
"""

import random
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date
from itertools import batched
from math import dist
from statistics import correlation, median

import httpx

from source_to_tap.ingestion import hubeau
from source_to_tap.ingestion.hubeau import Endpoint, HubeauClient, Row

DEPARTMENT = "33"
SINCE = date(2021, 1, 1)
UNTIL = date.today()
SHUFFLES = 5_000

# ADES network of the sanitary control of raw water used to produce drinking water.
RAW_WATER_NETWORK = "0000000028"

# Major ions: treatment barely changes them, so they carry the signature of the aquifer.
# Nitrate is the least conservative one: it is sometimes removed or diluted on purpose.
TRACERS = {
    "1303": "conductivity",
    "1338": "sulfate",
    "1337": "chloride",
    "1375": "sodium",
    "7073": "fluoride",
    "1340": "nitrate",
}
PFOA = "5347"

Networks = dict[str, set[str]]  # UDI code -> INSEE codes of the communes it serves
ByNetwork = dict[str, float]


def parse_result(text: str | None) -> float | None:
    """Read "18,9" or "<0,03" as a number; censored values count as their limit."""
    try:
        return float((text or "").lstrip("<>").replace(",", "."))
    except ValueError:
        return None


def fetch_all(client: HubeauClient, endpoint: Endpoint, **filters: str) -> list[Row]:
    slices = client.fetch_period(endpoint, SINCE, UNTIL, **filters)
    return [row for s in slices for row in s.rows]


def count_year(client: HubeauClient, endpoint: Endpoint, year: int, **filters: str) -> int:
    assert endpoint.date_from and endpoint.date_to

    def count(start: str, end: str) -> int:
        period = {str(endpoint.date_from): start, str(endpoint.date_to): end}
        return client.count(endpoint, **filters, **period)

    if not endpoint.midnight_end_field:
        return count(f"{year}-01-01", f"{year}-12-31")
    new_year = f"{year + 1}-01-01"
    return count(f"{year}-01-01", new_year) - count(new_year, new_year)


def report_volumes(client: HubeauClient) -> None:
    print(f"## Rows per sampling year, department {DEPARTMENT}\n")
    sources: list[tuple[Endpoint, dict[str, str]]] = [
        (hubeau.DIS_RESULTS, {"code_departement": DEPARTMENT}),
        (hubeau.DIS_RESULTS, {"code_departement": DEPARTMENT, "code_parametre": PFOA}),
        (hubeau.GROUNDWATER_ANALYSES, {"num_departement": DEPARTMENT}),
        (hubeau.RIVER_ANALYSES, {"code_departement": DEPARTMENT}),
    ]
    print("| year | tap | tap, PFOA only | groundwater | rivers |\n|---|---|---|---|---|")
    for year in range(2016, UNTIL.year + 1):
        counts = [count_year(client, endpoint, year, **filters) for endpoint, filters in sources]
        print(f"| {year} | " + " | ".join(f"{c:,}" for c in counts) + " |")
    totals = [client.count(endpoint, **filters) for endpoint, filters in sources]
    print("| all years | " + " | ".join(f"{t:,}" for t in totals) + " |")


def fetch_networks(client: HubeauClient, communes: Iterable[str]) -> Networks:
    networks: Networks = defaultdict(set)
    for codes in batched(sorted(communes), 20):  # at most 20 codes per request
        filters = {"code_commune": ",".join(codes), "annee": str(UNTIL.year)}
        for row in client.fetch(hubeau.COMMUNES_UDI, **filters):
            networks[row["code_reseau"]].add(row["code_commune"])
    return dict(networks)


def report_coverage(stations: list[Row], networks: Networks, population: dict[str, int]) -> None:
    print("\n## Link coverage\n")
    raw = [s for s in stations if RAW_WATER_NETWORK in (s["codes_reseau"] or [])]
    active = [s for s in raw if (s["date_fin_mesure"] or "") >= SINCE.isoformat()]
    linked = [s for s in active if s["codes_masse_eau_edl"]]
    print(f"- communes: {len(population)}, networks (UDI): {len(networks)}")
    print(f"- groundwater stations: {len(stations)}, raw drinking water: {len(raw)}")
    print(f"- ... sampled since {SINCE.year}: {len(active)}, with a water body: {len(linked)}")

    bodies: dict[str, set[str]] = defaultdict(set)
    for station in linked:
        bodies[station["code_insee"]].update(station["codes_masse_eau_edl"])
    per_network = {
        udi: set().union(*(bodies.get(c, set()) for c in communes))
        for udi, communes in networks.items()
    }
    covered = {udi for udi, found in per_network.items() if found}
    total = sum(population.values())
    for label, communes in (
        ("raw water station in the commune itself", population.keys() & bodies.keys()),
        ("... or in a commune of the same network", {c for u in covered for c in networks[u]}),
    ):
        share = sum(population[c] for c in communes) / total
        print(
            f"- {label}: {len(communes)} communes "
            f"({len(communes) / len(population):.0%}, {share:.0%} of population)"
        )
    print(f"- networks covered: {len(covered)} of {len(networks)}")
    print(f"- water bodies per network: {sorted(Counter(map(len, per_network.values())).items())}")


def report_abstraction(client: HubeauClient, stations: list[Row]) -> None:
    print("\n## Drinking water abstraction (BNPE)\n")
    volumes = client.fetch(
        hubeau.ABSTRACTION_VOLUMES, code_departement=DEPARTMENT, code_usage="AEP"
    )
    year = max(row["annee"] for row in volumes)
    works: dict[str, list[Row]] = defaultdict(list)
    for point in client.fetch(hubeau.ABSTRACTION_POINTS, code_departement=DEPARTMENT):
        works[point["code_ouvrage"]].append(point)

    known = {
        code for s in stations if s["codes_masse_eau_edl"] for code in (s["bss_id"], s["code_bss"])
    }
    total = groundwater = linked = 0.0
    for row in volumes:
        if row["annee"] != year:
            continue
        volume, points = row["volume"] or 0, works[row["code_ouvrage"]]
        total += volume
        groundwater += volume * any(p["code_type_milieu"] == "SOUT" for p in points)
        linked += volume * any(p["code_bss_point_eau"] in known for p in points)
    print(f"- volume abstracted in {year}: {total / 1e6:.1f} million m3")
    print(f"- from groundwater: {groundwater / total:.1%}")
    print(f"- matched to a station with a known water body: {linked / total:.1%}")


def median_relative_error(predicted: list[float], observed: list[float]) -> float:
    return median(abs(p - o) / o for p, o in zip(predicted, observed, strict=True) if o)


def upstream_medians(
    analyses: list[Row], stations: dict[str, Row], networks: Networks
) -> ByNetwork:
    """Median raw water value per network, each station weighing the same."""
    by_station: dict[str, list[float]] = defaultdict(list)
    for row in analyses:
        if row["bss_id"] in stations and row["resultat"] is not None:
            by_station[row["bss_id"]].append(row["resultat"])
    by_commune: dict[str, list[float]] = defaultdict(list)
    for bss_id, values in by_station.items():
        by_commune[stations[bss_id]["code_insee"]].append(median(values))
    upstream = {}
    for udi, communes in networks.items():
        if values := [v for c in communes for v in by_commune.get(c, [])]:
            upstream[udi] = median(values)
    return upstream


def tap_medians(results: list[Row]) -> ByNetwork:
    by_network: dict[str, list[float]] = defaultdict(list)
    for row in results:
        value = parse_result(row["resultat_alphanumerique"])
        if value is not None:
            for network in row["reseaux"]:
                by_network[network["code"]].append(value)
    return {udi: median(values) for udi, values in by_network.items()}


def nearest_networks(
    networks: Networks, centres: dict[str, tuple[float, float]], candidates: set[str]
) -> dict[str, str]:
    """Closest other network, from the mean of the town centres it serves."""
    middle = {}
    for udi in candidates:
        points = [centres[c] for c in networks[udi]]
        middle[udi] = tuple(sum(axis) / len(points) for axis in zip(*points, strict=True))
    return {
        udi: min(candidates - {udi}, key=lambda other: dist(middle[udi], middle[other]))
        for udi in candidates
    }


def report_tracers(
    client: HubeauClient,
    stations: list[Row],
    networks: Networks,
    centres: dict[str, tuple[float, float]],
) -> None:
    """Compare the signature of raw water with tap water, network by network.

    If the link were only a join artefact, the upstream value of the right network
    would not predict tap water better than the one of its neighbour.
    """
    print(f"\n## Tracer test, medians since {SINCE.year}\n")
    print(
        "| tracer | networks | Spearman | p (shuffled) | median error | neighbour's error "
        "| shuffled error | Spearman, all stations |\n|---|---|---|---|---|---|---|---|"
    )
    raw = {s["bss_id"]: s for s in stations if RAW_WATER_NETWORK in (s["codes_reseau"] or [])}
    everything = {s["bss_id"]: s for s in stations}
    rng = random.Random(0)
    for code, name in TRACERS.items():
        results = fetch_all(
            client, hubeau.DIS_RESULTS, code_departement=DEPARTMENT, code_parametre=code
        )
        analyses = fetch_all(
            client, hubeau.GROUNDWATER_ANALYSES, num_departement=DEPARTMENT, code_param=code
        )
        tap = tap_medians(results)
        upstream = upstream_medians(analyses, raw, networks)
        common = sorted(upstream.keys() & tap.keys())
        predicted, observed = [upstream[u] for u in common], [tap[u] for u in common]
        rho = correlation(predicted, observed, method="ranked")

        neighbour = nearest_networks(networks, centres, set(common))
        from_neighbour = [upstream[neighbour[u]] for u in common]

        shuffled, as_good, errors = predicted.copy(), 0, []
        for _ in range(SHUFFLES):
            rng.shuffle(shuffled)
            as_good += correlation(shuffled, observed, method="ranked") >= rho
            errors.append(median_relative_error(shuffled, observed))

        unfiltered = upstream_medians(analyses, everything, networks)
        both = sorted(unfiltered.keys() & tap.keys())
        rho_unfiltered = correlation(
            [unfiltered[u] for u in both], [tap[u] for u in both], method="ranked"
        )
        print(
            f"| {name} | {len(common)} | {rho:.2f} | {(as_good + 1) / (SHUFFLES + 1):.4f} "
            f"| {median_relative_error(predicted, observed):.0%} "
            f"| {median_relative_error(from_neighbour, observed):.0%} "
            f"| {median(errors):.0%} | {rho_unfiltered:.2f} |"
        )


def main() -> None:
    # Official commune list; only used for denominators and town centres.
    communes = httpx.get(
        f"https://geo.api.gouv.fr/departements/{DEPARTMENT}/communes",
        params={"fields": "code,population,centre"},
        timeout=30,
    ).json()
    population = {c["code"]: c["population"] for c in communes}
    centres = {c["code"]: tuple(c["centre"]["coordinates"]) for c in communes}

    print(f"Run on {UNTIL}\n")
    with HubeauClient() as client:
        report_volumes(client)
        networks = fetch_networks(client, population)
        stations = client.fetch(hubeau.GROUNDWATER_STATIONS, num_departement=DEPARTMENT)
        report_coverage(stations, networks, population)
        report_abstraction(client, stations)
        report_tracers(client, stations, networks, centres)


if __name__ == "__main__":
    main()
