# Phase 2 data platform tasks. Run from the repo root: make -C dataplatform up PROFILE=lake
# Run `make -C dataplatform help` for the list. One stage stack runs at a time (see README.md).
SHELL := /bin/bash
# No "Entering/Leaving directory" lines: they print the absolute path of the checkout.
MAKEFLAGS += --no-print-directory
.DEFAULT_GOAL := help

PROJECT := milk10k-data
PROFILES := lake batch stream orchestration features
PROFILE ?=

# The env file is optional: without dataplatform/.env the defaults of compose.yaml apply.
ENV_FILE := $(if $(wildcard .env),--env-file .env,)
COMPOSE = docker compose -p $(PROJECT) -f compose/compose.yaml $(ENV_FILE)

# Variables that must be set (non-empty) in .env before a profile starts. Values are never printed.
REQUIRED_lake := MINIO_ROOT_USER MINIO_ROOT_PASSWORD LAKE_S3_ACCESS_KEY LAKE_S3_SECRET_KEY CATALOG_DB_USER CATALOG_DB_PASSWORD

# Package folder under DP_DATA_DIR to ingest (its dataset_id; must have a row in ingest/dataset_releases.csv).
DATASET ?= isic2018_task3_train

SPARK_RUN = $(COMPOSE) run --rm --no-deps spark /opt/spark/bin/spark-submit
# Phase 2 Python environment (uv project in this folder; never phase 1's serving/.venv).
UV_EXPORT = uv export --project . --frozen --no-dev --no-group spark --no-emit-project --no-header -q
TRINO_EXEC = $(COMPOSE) exec -T trino trino --catalog lake

.PHONY: lock check-lock test help up down status config check-profile check-env check-data spark-image catalog-check ingest upload bronze query queries trino-check lake-ls trino-shell

help: ## List the targets
	@grep -E '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'
	@echo "  PROFILE is one of: $(PROFILES)"

check-profile:
	@case " $(PROFILES) " in *" $(PROFILE) "*) ;; *) \
		echo "set PROFILE to one of: $(PROFILES) (got '$(PROFILE)')" >&2; exit 1;; esac

check-env: check-profile
	@missing=""; for name in $(REQUIRED_$(PROFILE)); do \
		grep -qE "^$$name=.+" .env 2>/dev/null || missing="$$missing $$name"; done; \
	if [ -n "$$missing" ]; then echo "set these in dataplatform/.env (see .env.example):$$missing" >&2; exit 1; fi

up: check-env ## Start the services of PROFILE in the background
	@if [ -z "$$($(COMPOSE) --profile $(PROFILE) config --services)" ]; then \
		echo "profile $(PROFILE) has no services yet: nothing started"; \
	else $(COMPOSE) --profile $(PROFILE) up -d --wait; fi

down: check-profile ## Stop and remove the services of PROFILE (volumes are kept)
	$(COMPOSE) --profile $(PROFILE) down

status: ## Show the containers of the project (all profiles)
	$(COMPOSE) --profile '*' ps -a

config: ## Validate the Compose model (prints nothing, so no secret from .env is shown); PROFILE is optional
	$(COMPOSE) $(if $(PROFILE),--profile $(PROFILE),) config --quiet && echo "compose model valid"

check-data:
	@grep -qE '^DP_DATA_DIR=.+' .env 2>/dev/null || { echo "set DP_DATA_DIR in dataplatform/.env (see .env.example)" >&2; exit 1; }

spark-image: ## Build the Spark job image (pinned base digest and jar checksums)
	$(COMPOSE) --profile lake-jobs build spark

catalog-check: ## Prove Spark and Trino share the Iceberg catalog (lake profile must be up)
	$(SPARK_RUN) /opt/dataplatform/jobs/catalog_check.py create
	$(TRINO_EXEC) --file /opt/checks/catalog_check.sql
	$(SPARK_RUN) /opt/dataplatform/jobs/catalog_check.py list

upload: check-data ## Upload the sample images and sidecar files to bucket raw (skips unchanged objects)
	$(COMPOSE) run --rm --no-deps spark python3 /opt/dataplatform/ingest/upload_images.py --package-dir /source/$(DATASET)

bronze: check-data ## Write the bronze tables from the manifest and metadata (MERGE; no write when nothing changed)
	$(SPARK_RUN) /opt/dataplatform/jobs/bronze_isic.py --dataset $(DATASET)

ingest: upload bronze ## Upload then write bronze for DATASET (default isic2018_task3_train); lake profile must be up

query: ## Run one saved Trino query, e.g. Q=01_images_per_dataset (files in trino/queries/)
	@test -n "$(Q)" || { echo "set Q to one of: $(basename $(notdir $(wildcard trino/queries/*.sql)))" >&2; exit 1; }
	$(TRINO_EXEC) --output-format ALIGNED --file /opt/queries/$(Q).sql

queries: ## Run the three saved Trino queries
	@for q in $(basename $(notdir $(wildcard trino/queries/*.sql))); do echo "== $$q"; \
		$(TRINO_EXEC) --output-format ALIGNED --file /opt/queries/$$q.sql || exit 1; done

trino-check: ## Run a helper SQL file from trino/checks/, e.g. C=bronze_snapshots
	@test -n "$(C)" || { echo "set C to one of: $(basename $(notdir $(wildcard trino/checks/*.sql)))" >&2; exit 1; }
	$(TRINO_EXEC) --output-format ALIGNED --file /opt/checks/$(C).sql

lake-ls: ## List buckets, sizes, image objects and bronze files with mc, as the MinIO user lake
	$(COMPOSE) run --rm --no-deps --entrypoint bash minio-init /init/ls.sh

trino-shell: ## Open the Trino CLI on catalog lake (lake profile must be up)
	$(COMPOSE) exec trino trino --catalog lake

lock: ## Re-lock the phase 2 Python environment (uv.lock) and export the job image requirements (hashed)
	uv lock --project .
	$(UV_EXPORT) -o spark/requirements.txt

check-lock: ## Fail when uv.lock is stale or spark/requirements.txt differs from it
	uv lock --project . --check
	@$(UV_EXPORT) | diff -q - spark/requirements.txt >/dev/null \
		|| { echo "spark/requirements.txt differs from uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@echo "uv.lock and spark/requirements.txt are in sync"

test: ## Host tests of the phase 2 code (uv environment dataplatform/.venv)
	uv run --project . pytest -q
