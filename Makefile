.DEFAULT_GOAL := help
.PHONY: help install up down psql lint format test

help: ## List available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install: ## Install dependencies and git hooks
	uv sync
	uv run pre-commit install

.env:
	cp .env.example .env
	@echo "Created .env from .env.example; review it before going further."

up: .env ## Start Postgres + pgvector and wait until healthy
	docker compose up -d --wait

down: ## Stop containers (data volume is kept)
	docker compose down

psql: ## Open a psql shell on the local database
	docker compose exec postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

lint: ## Lint, check formatting and type-check
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

format: ## Auto-fix lint issues and format code
	uv run ruff check --fix .
	uv run ruff format .

test: .env ## Run the test suite with coverage (needs make up)
	uv run --env-file .env pytest
