# Source to Tap

[![CI](https://github.com/ligsow6/source-to-tap/actions/workflows/ci.yml/badge.svg)](https://github.com/ligsow6/source-to-tap/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](.python-version)

An AI agent that explains what's in your tap water, and where it comes from, by linking French
drinking-water tests to the groundwater and rivers upstream.

> **Status:** early development. Ingestion into Postgres works; the warehouse, the agent and the
> web page do not exist yet.

## Why

Several sites already map drinking-water quality by commune. This project goes further:

1. **Trace water back to its source**: link distributed water to the groundwater bodies and
   rivers upstream.
2. **Trends over time**, not a single snapshot, including the effect of generalised PFAS
   monitoring since 2026.
3. **A conversational agent** that quantifies, cites regulations and explains the caveats.

Scope: Gironde first, then Nouvelle-Aquitaine.

## Quickstart

Requirements: [uv](https://docs.astral.sh/uv/), Docker, GNU Make.

```sh
make install   # dependencies + git hooks
make up        # Postgres 16 + pgvector (creates .env from .env.example on first run)
make lint
make test      # integration tests use a separate database on the same server
make down
```

Load raw data for Gironde, then rerun it at will: only new or corrected rows are written.

```sh
make backfill DEPT=33 START=2025-03-01 END=2025-03-31   # one month, about 15 seconds
make backfill DEPT=33                                   # since 2016, about 8 GB
```

## Data sources

Data comes from [Hub'Eau](https://hubeau.eaufrance.fr/) under the
[Licence Ouverte / Open Licence Etalab 2.0](https://www.etalab.gouv.fr/licence-ouverte-open-licence/).

- Tap water quality: DIS dataset of the French health ministry
- Groundwater quality: ADES
- River quality: Naïades
- Water abstraction: BNPE

See [docs/data-sources.md](docs/data-sources.md) for volumes and known traps, and
[ADR 0001](docs/adr/0001-source-to-tap-link.md) for how tap water is linked to its source.

## Roadmap

Tracked in GitHub milestones (M0 to M8).

## License

Code released under the [MIT License](LICENSE).
