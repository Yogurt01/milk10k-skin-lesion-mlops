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
REQUIRED_batch := $(REQUIRED_lake) CLINIC_DB_USER CLINIC_DB_PASSWORD CLINIC_READER_USER CLINIC_READER_PASSWORD DP_REPORTS_DIR

# Package folder under DP_DATA_DIR to ingest (its dataset_id; must have a row in ingest/dataset_releases.csv).
DATASET ?= isic2018_task3_train

SPARK_RUN = $(COMPOSE) run --rm --no-deps spark /opt/spark/bin/spark-submit
# Phase 2 Python environment (uv project in this folder; never phase 1's serving/.venv).
UV_EXPORT = uv export --project . --frozen --no-dev --no-group spark --group test --no-emit-project --no-header -q
# Flink image environment: separate uv project (PyFlink pins pyarrow<21, pandas<2.3); runtime packages only.
FLINK_UV_EXPORT = uv export --project flink --frozen --no-dev --no-emit-project --no-header -q
TRINO_EXEC = $(COMPOSE) exec -T trino trino --catalog lake

.PHONY: reports-dir bronze-change-test gx gx-fail gx-results gx-docs catalyst gold batch image-stats silver clinic-seed clinic-reseed clinic-check lock check-lock test test-image help up down status config check-profile check-env check-data spark-image catalog-check ingest upload bronze query queries trino-check lake-ls trino-shell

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

lock: ## Re-lock both phase 2 Python environments (uv.lock, flink/uv.lock) and export the image requirements (hashed)
	uv lock --project .
	$(UV_EXPORT) -o spark/requirements.txt
	uv lock --project flink
	$(FLINK_UV_EXPORT) -o flink/requirements.txt

check-lock: ## Fail when a lock is stale or an image requirements file differs from its lock
	uv lock --project . --check
	@$(UV_EXPORT) | diff -q - spark/requirements.txt >/dev/null \
		|| { echo "spark/requirements.txt differs from uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	uv lock --project flink --check
	@$(FLINK_UV_EXPORT) | diff -q - flink/requirements.txt >/dev/null \
		|| { echo "flink/requirements.txt differs from flink/uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@echo "uv.lock, flink/uv.lock and both requirements files are in sync"

test: ## Host tests of the phase 2 code (uv environment dataplatform/.venv); Spark tests are skipped here
	uv run --project . pytest -q

# The same tests inside the job image, plus the Spark ones (Java 17, Iceberg jars, local Hadoop catalog in /tmp).
# This folder is mounted read-only; no cache or bytecode is written into it.
test-image: ## All phase 2 tests inside the Spark job image, Spark tests included (no running services needed)
	$(COMPOSE) run --rm --no-deps -v "$(CURDIR):/work:ro" -w /work -e PYTHONDONTWRITEBYTECODE=1 \
		-e PYTHONPATH=/opt/spark/python/lib/pyspark.zip:/opt/spark/python/lib/py4j-0.10.9.9-src.zip \
		--entrypoint python spark -m pytest -q -p no:cacheprovider

clinic-seed: check-data ## Seed clinic-db with the SYNTHETIC records (fixed seed; nothing written when unchanged)
	$(COMPOSE) run --rm --no-deps clinic-seed --dataset $(DATASET)

clinic-reseed: check-data ## Reload clinic-db from the seed even when unchanged (reproducibility check)
	$(COMPOSE) run --rm --no-deps clinic-seed --dataset $(DATASET) --force

clinic-check: ## Row counts and table checksums of clinic-db; prove the Spark account is read-only
	$(COMPOSE) run --rm --no-deps clinic-seed --check
	@$(COMPOSE) exec -T clinic-db sh -c 'PGPASSWORD="$$CLINIC_READER_PASSWORD" psql -h 127.0.0.1 -U "$$CLINIC_READER_USER" -d clinic -qAt \
		-c "SELECT '"'"'read-only account: '"'"' || count(*) || '"'"' patients readable'"'"' FROM clinic.patients" \
		-c "INSERT INTO clinic.patients (patient_id, fitzpatrick_skin_type) VALUES ('"'"'PT_999999'"'"', 1)" 2>&1' \
		| sed 's/^ERROR: */write refused: /'

silver: reports-dir ## Build the silver tables from bronze and clinic-db (JDBC); prints dedup and reconciliation counts
	$(SPARK_RUN) /opt/dataplatform/jobs/silver.py

# The job containers run as uid 185 (user spark of the Spark image): an ACL gives that user (and, by default ACL, the
# host user) write access to DP_REPORTS_DIR without opening it to everyone. The path is never printed.
JOB_UID := 185
reports-dir: ## Create DP_REPORTS_DIR (outside the repo) and let the job containers write to it
	@dir=$$(sed -n 's/^DP_REPORTS_DIR=//p' .env 2>/dev/null); \
	test -n "$$dir" || { echo "set DP_REPORTS_DIR in dataplatform/.env (see .env.example)" >&2; exit 1; }; \
	mkdir -p "$$dir" && setfacl -m u:$(JOB_UID):rwx,d:u:$(JOB_UID):rwx,d:u:$$(id -u):rwx "$$dir" \
		&& echo "reports folder ready (job user uid $(JOB_UID) may write)"

image-stats: ## Compute image statistics for new silver images (MinIO objects, 4 local cores); nothing when unchanged
	$(SPARK_RUN) --master 'local[4]' /opt/dataplatform/jobs/image_stats.py

gold: ## Build the gold feature tables (versioned, insert-only; nothing written when features are unchanged)
	$(SPARK_RUN) /opt/dataplatform/jobs/gold.py

batch: silver image-stats gold ## Silver, image statistics, then gold (clinic-db seeded, batch profile up)

catalyst: reports-dir ## Compare join plans and timings with and without broadcast; writes docs/catalyst-joins.md
	$(SPARK_RUN) --driver-memory 2g /opt/dataplatform/jobs/catalyst_joins.py
	@dir=$$(sed -n 's/^DP_REPORTS_DIR=//p' .env); cp "$$dir/catalyst-joins.md" docs/catalyst-joins.md \
		&& echo "copied to docs/catalyst-joins.md"

GX_RUN = $(SPARK_RUN) /opt/dataplatform/quality/run_checkpoint.py
gx: reports-dir ## Run the GX checkpoints on silver: exit 0 pass, 1 failed expectation, 2 error (Data Docs in DP_REPORTS_DIR)
	$(GX_RUN) --namespace silver

gx-fail: reports-dir ## Copy silver with known faults to lake.gx_faults, expect the checkpoint to fail (exit 1), drop it
	$(SPARK_RUN) /opt/dataplatform/quality/inject_faults.py create
	@status=0; $(GX_RUN) --namespace gx_faults || status=$$?; \
	$(SPARK_RUN) /opt/dataplatform/quality/inject_faults.py drop; \
	if [ $$status -eq 1 ]; then echo "gx-fail: the checkpoint failed as expected (exit 1)"; \
	else echo "gx-fail: expected exit 1, got $$status" >&2; exit 1; fi

gx-results: ## Write docs/gx-results.md from the last passing and failing GX runs (summaries in DP_REPORTS_DIR)
	@dir=$$(sed -n 's/^DP_REPORTS_DIR=//p' .env); \
	(cat quality/gx-results-header.md "$$dir/gx/results-silver.md"; echo; cat "$$dir/gx/results-gx_faults.md") \
		> docs/gx-results.md && echo "written: docs/gx-results.md"

GX_DOCS_PORT ?= 18212
gx-docs: ## Serve the GX Data Docs on http://127.0.0.1:18212 (host Python, Ctrl-C to stop); no file path in the URL
	@dir=$$(sed -n 's/^DP_REPORTS_DIR=//p' .env); \
	echo "GX Data Docs: http://127.0.0.1:$(GX_DOCS_PORT)/index.html (Ctrl-C to stop)"; \
	python3 -m http.server $(GX_DOCS_PORT) --bind 127.0.0.1 --directory "$$dir/gx/uncommitted/data_docs/local_site" \
		2>&1 | grep --line-buffered -v '^Serving HTTP'


bronze-change-test: check-data ## Test the bronze changed-row path in lake.bronze_test (copied package files; dropped after)
	$(SPARK_RUN) /opt/dataplatform/jobs/bronze_change_test.py --dataset $(DATASET)
