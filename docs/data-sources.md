# Data sources

What we use from [Hub'Eau](https://hubeau.eaufrance.fr/), how the APIs really behave, and how
much data Gironde (department 33) represents.

Everything here was checked against the live APIs on 2026-12-14. The figures come from
`uv run python scripts/m1_feasibility.py`, which can be rerun at any time. Counts move as the
sources are updated.

## Endpoints

Base URL: `https://hubeau.eaufrance.fr/api`

| Data | Path | Origin | Natural key |
|---|---|---|---|
| Tap water results | `v1/qualite_eau_potable/resultats_dis` | Health ministry, DIS dataset | `code_prelevement`, `code_parametre_se`, `code_lieu_analyse` |
| Commune to network links | `v1/qualite_eau_potable/communes_udi` | Health ministry, DIS dataset | `code_commune`, `code_reseau`, `annee`, `nom_quartier` |
| Groundwater stations | `v1/qualite_nappes/stations` | ADES | `bss_id` |
| Groundwater analyses | `v1/qualite_nappes/analyses` | ADES | `bss_id`, `date_debut_prelevement`, `code_param`, `code_fraction`, `code_lieu_analyse`, `code_methode` |
| River stations | `v2/qualite_rivieres/station_pc` | Naïades | `code_station` |
| River analyses | `v2/qualite_rivieres/analyse_pc` | Naïades | `code_analyse` |
| Abstraction points | `v1/prelevements/referentiel/points_prelevement` | BNPE | `code_point_prelevement` |
| Abstracted volumes | `v1/prelevements/chroniques` | BNPE | `code_ouvrage`, `annee`, `code_usage` |

The keys were checked on all the Gironde rows we load: analyses since 2016, every row of the other
tables (drinking water use only for abstracted volumes). The only duplicates are 19 groundwater
rows, see [Data traps](#data-traps).

`code_lieu_analyse` is needed because pH is measured twice per sample, on site (`T`) and in the
laboratory (`L`).

## Volumes for Gironde

Rows per sampling year:

| Year | Tap water | Groundwater | Rivers |
|---|---|---|---|
| 2016 | 133,892 | 30,355 | 86,601 |
| 2017 | 136,115 | 45,744 | 92,679 |
| 2018 | 138,069 | 31,396 | 99,771 |
| 2019 | 143,354 | 45,938 | 93,179 |
| 2020 | 146,327 | 30,729 | 106,326 |
| 2021 | 152,783 | 44,264 | 117,187 |
| 2022 | 181,655 | 50,252 | 142,736 |
| 2023 | 183,687 | 75,580 | 112,664 |
| 2024 | 179,711 | 67,910 | 173,149 |
| 2025 | 187,619 | 55,323 | 132,766 |
| 2026 (partial) | 121,470 | 10,415 | 0 |
| **All years** | **1,704,682** | **935,833** | **1,619,674** |

Tap water results start in 2016. The full history is about 4.3 million rows, which is fine for
Postgres on a small machine.

## Raw layer

`make backfill DEPT=33` loads these sources into the `raw` schema, one table per endpoint. Each
row keeps the API response untouched in `payload` (JSONB), with `source_endpoint`,
`request_params`, `batch_id` and `ingested_at`.

- **Reloading is safe.** Rows are matched on the natural key. A row is rewritten only if its
  payload changed, so `ingested_at` is the last time the source changed it, not the last time we
  read it. Previous versions are not kept.
- **Deletions are not detected.** A row withdrawn by the source, or whose key changed, stays.
- **Each slice is one transaction.** After a failure, run the same command again.

Gironde from 2016-01-01 to 2026-12-24:

| Table | Rows | Size with index |
|---|---|---|
| `dis_results` | 1,724,936 | 2,993 MB |
| `river_analyses` | 1,157,058 | 3,382 MB |
| `groundwater_analyses` | 487,906 | 1,572 MB |
| `abstraction_points` | 8,347 | 10 MB |
| `communes_udi` | 6,253 | 4 MB |
| `abstraction_volumes` | 5,918 | 8 MB |
| `groundwater_stations` | 1,452 | 3 MB |
| `river_stations` | 254 | 0.6 MB |

For the three analysis tables, the rows of every year match the count given by the API. Loading
the whole period a second time, cut at other dates, wrote no row.

`communes_udi` is queried with the networks found in tap water results, because it has no
department filter. This also returns communes that have since been merged.

## API behaviour to know about

**Access depth.** A query gives access to 20,000 rows at most (`page` x `size`). The drinking
water API does not enforce it today, but we do not rely on that. One month can exceed the limit: 23,304 river analyses in March 2024. The client halves the period until each slice
fits in a single page, which also avoids paginating over ties in the sort order.

**Unknown parameters are ignored.** A misspelled filter returns the whole unfiltered dataset with
a success status. Names differ between APIs (`code_departement`, `num_departement`), so the client
checks them before any call.

**Groundwater end dates stop at midnight.** `date_fin_prelevement=2024-10-01` drops samples taken
during that day. This is not documented. The client asks for one more day and filters the rows.
After the fix, rows fetched match the API counts for 2023, 2024 and 2025 on all three sources.

**Status 206** means that the result has more rows than the page. It is a success.

**List filters** of the drinking water API accept at most 20 codes. `communes_udi` has no
department filter, so codes are sent in batches.

**Rate limit.** No limit is given in the documentation pages or the terms of use, which only
mention abusive use. The client stays at 5 requests per second and retries 429, 5xx and network
errors with exponential backoff.

## Data traps

**Censored tap water results look like zeros.** `resultat_alphanumerique` is `"<0,03"` but
`resultat_numerique` is `0.0`. This concerns 52% of the 2025 rows. The numeric field must never be
used alone: parse the text, keep the limit and an `is_censored` flag.

**Censoring is coded differently upstream.** In ADES and Naïades the result holds the limit, and
the remark code tells it is censored: 10 (below quantification) in both, and also 2 (below
detection) in ADES. ADES code 0 means that the analysis was not done.

**Qualitative results have numeric codes.** "Aspect normal" comes with `0.0`.

**A few groundwater measures are published twice.** In Gironde since 2016, 172 groups of rows share
the same station, time, parameter, fraction and place of analysis. Most are real measures done with
two methods, hence `code_methode` in the key. The 19 pairs left are turbidity values of May 2019:
18 exact copies, and one that differs only by its validation status. The raw layer keeps them all,
numbered by `occurrence`.

**Not every station is a source.** 906 of the 1,452 groundwater stations in Gironde belong to the
monitoring of industrial sites. Raw water used for drinking water is identified by the ADES
network `0000000028` (470 stations).

**Blurred coordinates.** Since 2025-12-23, drinking water abstraction points are given the
coordinates of the main town of their commune. We link by commune and water body only, and never
try to recover the real position.

**PFAS are recent here.** No PFOA result exists for tap water in Gironde before 2025: 240 in 2025,
195 so far in 2026. There is no long-term PFAS trend to show from this source.

**Not searched is not the same as not detected.** The list of parameters depends on the sample and
on the year.

## Freshness

| Source | Documented update | Latest sample in Gironde |
|---|---|---|
| Tap water | monthly | 2026-09-30 |
| Groundwater | synchronised with ADES | 2026-06-29 |
| Rivers | synchronised with Naïades | 2025-12-18 |

Samples are published weeks to months after they are taken. A daily job reading the last 14 days
of *sampling* dates would miss most of them. Groundwater and rivers can be filtered on the update
date (`date_min_maj`, `date_debut_maj`); tap water cannot and needs a window of several months.
The choice belongs to the scheduled ingestion.

## Licence

Hub'Eau data is published under the
[Licence Ouverte / Open Licence Etalab](https://www.etalab.gouv.fr/licence-ouverte-open-licence/).
The feasibility script also reads the list of communes, their population and town centres from
[geo.api.gouv.fr](https://geo.api.gouv.fr/decoupage-administratif).
