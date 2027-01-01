# Phase 2 data platform tasks. Run from the repo root: make -C dataplatform up PROFILE=lake
# Run `make -C dataplatform help` for the list. One stage stack runs at a time (see README.md).
SHELL := /bin/bash
# No "Entering/Leaving directory" lines: they print the absolute path of the checkout.
MAKEFLAGS += --no-print-directory
.DEFAULT_GOAL := help

# Compose project name. Override it for a separate set of containers, networks and volumes, e.g. a fresh-clone check:
# make -C dataplatform demo-lake PROJECT=milk10k-fresh. The Airflow job containers join that project's network.
PROJECT := milk10k-data
export DP_PROJECT := $(PROJECT)
PROFILES := lake batch stream orchestration features freshen
PROFILE ?=

# The env file is optional: without dataplatform/.env the defaults of compose.yaml apply.
ENV_FILE := $(if $(wildcard .env),--env-file .env,)
COMPOSE = docker compose -p $(PROJECT) -f compose/compose.yaml $(ENV_FILE)

# Variables that must be set (non-empty) in .env before a profile starts. Values are never printed.
REQUIRED_lake := MINIO_ROOT_USER MINIO_ROOT_PASSWORD LAKE_S3_ACCESS_KEY LAKE_S3_SECRET_KEY CATALOG_DB_USER CATALOG_DB_PASSWORD
CLINIC_ACCOUNTS := CLINIC_DB_USER CLINIC_DB_PASSWORD CLINIC_READER_USER CLINIC_READER_PASSWORD CLINIC_CDC_USER CLINIC_CDC_PASSWORD
REQUIRED_batch := $(REQUIRED_lake) $(CLINIC_ACCOUNTS) DP_REPORTS_DIR
REQUIRED_stream := $(CLINIC_ACCOUNTS) DP_DATA_DIR DP_REPORTS_DIR
AIRFLOW_SECRETS := AIRFLOW_DB_USER AIRFLOW_DB_PASSWORD AIRFLOW_ADMIN_PASSWORD AIRFLOW_FERNET_KEY AIRFLOW_API_SECRET_KEY \
	AIRFLOW_JWT_SECRET
FEAST_SECRETS := FEAST_REGISTRY_DB_USER FEAST_REGISTRY_DB_PASSWORD VALKEY_PASSWORD
REQUIRED_orchestration := $(REQUIRED_batch) DP_DATA_DIR $(AIRFLOW_SECRETS) $(FEAST_SECRETS)
REQUIRED_features := $(REQUIRED_lake) $(FEAST_SECRETS)
REQUIRED_freshen := $(REQUIRED_lake) $(CLINIC_ACCOUNTS) DP_DATA_DIR DP_REPORTS_DIR $(FEAST_SECRETS)

# Package folder under DP_DATA_DIR to ingest (its dataset_id; must have a row in ingest/dataset_releases.csv).
DATASET ?= isic2018_task3_train

SPARK_RUN = $(COMPOSE) run --rm --no-deps spark /opt/spark/bin/spark-submit
# Spark job image. `make spark-image` also tags it with the git short sha of the last commit that changed the code
# baked into it ("-dirty" when those folders have uncommitted changes); the Airflow tasks run that tag (DP_JOB_IMAGE
# in compose.yaml). A commit that changes only docs, the DAG or Compose keeps the tag.
JOB_IMAGE := milk10k-data/spark:4.1.4-iceberg1.12.0-py3.12
CODE_DIRS := spark quality ingest reference .dockerignore
GIT_SHA := $(or $(shell git log -1 --format=%h --abbrev=7 -- $(CODE_DIRS) 2>/dev/null),unknown)$(shell git status --porcelain -- $(CODE_DIRS) 2>/dev/null | grep -q . && echo -dirty)
export GIT_SHA
# Feast image (feast/Dockerfile: a Java 17 runtime, the Spark install and the lake jars, its own venv): tagged the same
# way, with the sha of the last commit that changed the Spark settings, the Spark session helper it copies, the Feast
# requirements or the feature repository.
FEAST_IMAGE := milk10k-data/feast:0.69.0-py3.12
FEAST_CODE_DIRS := spark/conf spark/jobs/lake_session.py spark/jobs/source_gold_ddl.py feast feature_repo
FEAST_GIT_SHA := $(or $(shell git log -1 --format=%h --abbrev=7 -- $(FEAST_CODE_DIRS) 2>/dev/null),unknown)$(shell git status --porcelain -- $(FEAST_CODE_DIRS) 2>/dev/null | grep -q . && echo -dirty)
export FEAST_GIT_SHA
# Group of the Docker socket, for the Docker API proxy of the orchestration profile (like phase 1's ci-up).
DOCKER_GID := $(shell stat -c %g /var/run/docker.sock 2>/dev/null)
export DOCKER_GID
AIRFLOW_IMAGE := milk10k-data/airflow:3.4.1-py3.12
# Phase 2 Python environment (uv project in this folder; never phase 1's serving/.venv).
UV_EXPORT = uv export --project . --frozen --no-dev --no-group spark --no-group feast --no-group test --no-emit-project --no-header -q
# Test target of the Spark job image: pytest and its dependencies only (the runtime target has no test tools).
UV_EXPORT_TEST = uv export --project . --frozen --only-group test --no-emit-project --no-header -q
# Feast image environment: the same lock with group feast, without the PyPI pyspark (the base image has Spark).
FEAST_UV_EXPORT = uv export --project . --frozen --no-dev --no-group spark --group feast --group test --no-emit-project \
	--no-emit-package pyspark --no-header -q
# Flink image environment: separate uv project (PyFlink pins pyarrow<21, pandas<2.3); runtime packages only.
FLINK_UV_EXPORT = uv export --project flink --frozen --no-dev --no-emit-project --no-header -q
FLINK_UV_EXPORT_TEST = uv export --project flink --frozen --only-group test --no-emit-project --no-header -q
TRINO_EXEC = $(COMPOSE) exec -T trino trino --catalog lake

.PHONY: reports-dir bronze-change-test gx gx-fail gx-results gx-docs catalyst gold batch image-stats silver clinic-seed clinic-reseed clinic-check lock check-lock test test-image spark-test-image help up down status config check-profile check-env check-data spark-image catalog-check ingest upload bronze query queries trino-check lake-ls trino-shell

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
	@if [ "$(PROFILE)" = orchestration ]; then \
		docker image inspect $(JOB_IMAGE)-$(GIT_SHA) >/dev/null 2>&1 || { \
			echo "job image $(JOB_IMAGE)-$(GIT_SHA) not built: make -C dataplatform spark-image" >&2; exit 1; }; \
		docker image inspect $(FEAST_IMAGE)-$(FEAST_GIT_SHA) >/dev/null 2>&1 || { \
			echo "Feast image $(FEAST_IMAGE)-$(FEAST_GIT_SHA) not built: make -C dataplatform feast-image" >&2; exit 1; }; \
		docker image inspect $(AIRFLOW_IMAGE) >/dev/null 2>&1 || { \
			echo "Airflow image not built: make -C dataplatform airflow-image" >&2; exit 1; }; \
		echo "Airflow tasks will run $(JOB_IMAGE)-$(GIT_SHA) and $(FEAST_IMAGE)-$(FEAST_GIT_SHA)"; fi
	@if [ -z "$$($(COMPOSE) --profile $(PROFILE) config --services)" ]; then \
		echo "profile $(PROFILE) has no services yet: nothing started"; \
	else $(COMPOSE) --profile $(PROFILE) up -d --wait; fi

# Job services that run in the background (writer, freshen consumer) belong to a -jobs profile: `down` stops them with
# their stage, otherwise they keep running and keep the project network in use.
DOWN_PROFILES_stream := stream-jobs
DOWN_PROFILES_freshen := stream-jobs freshen-jobs
down: check-profile ## Stop and remove the services of PROFILE and its background jobs (volumes are kept)
	$(COMPOSE) --profile $(PROFILE) $(foreach p,$(DOWN_PROFILES_$(PROFILE)),--profile $(p)) down

status: ## Show the containers of the project (all profiles)
	$(COMPOSE) --profile '*' ps -a

config: ## Validate the Compose model (prints nothing, so no secret from .env is shown); PROFILE is optional
	$(COMPOSE) $(if $(PROFILE),--profile $(PROFILE),) config --quiet && echo "compose model valid"

env: ## Create .env from .env.example if missing and fill every empty credential (names printed, values never)
	@python3 tools/env_init.py .env

fetch-sample: ## Install isic-cli (isolated uv tool) and download the ISIC 2018 sample into DP_DATA_DIR (resumable)
	uv tool install -q isic-cli==12.8.0 --with retryable-requests==0.1.2
	python3 ingest/fetch_isic_sample.py

# One command per local stage: demo-<stage> starts the stage's stack and runs its demo on the sample, stop-<stage>
# stops it (volumes are kept). One stage at a time; the order lake, batch, stream, orchestration, features, freshen
# builds what the later stages read (see docs/README.md). Each demo first builds the images of the current commit that
# are missing.
demo-lake: ## Lake demo: start MinIO, catalog and Trino, upload the sample, write bronze, run a saved query
	@docker image inspect $(JOB_IMAGE)-$(GIT_SHA) >/dev/null 2>&1 || $(MAKE) spark-image
	@$(MAKE) up PROFILE=lake
	@$(MAKE) ingest
	@$(MAKE) query Q=01_images_per_dataset

stop-lake: ## Stop the lake demo
	@$(MAKE) down PROFILE=lake

demo-batch: ## Batch demo: bronze (no change if done), clinic seed, silver, image statistics, gold, GX pass and GX fail
	@docker image inspect $(JOB_IMAGE)-$(GIT_SHA) >/dev/null 2>&1 || $(MAKE) spark-image
	@$(MAKE) reports-dir
	@$(MAKE) up PROFILE=batch
	@$(MAKE) ingest
	@$(MAKE) clinic-seed
	@$(MAKE) clinic-check
	@$(MAKE) batch
	@$(MAKE) gx
	@$(MAKE) gx-fail

stop-batch: ## Stop the batch demo
	@$(MAKE) down PROFILE=batch

demo-stream: ## Stream demo: CDC connector, writer at 1 visit/s, both Flink jobs (1 min windows), wait for windows
	@docker image inspect $(FLINK_IMAGE) >/dev/null 2>&1 || $(MAKE) flink-image
	@$(MAKE) up PROFILE=stream
	@$(MAKE) clinic-seed
	@$(MAKE) cdc-setup
	@$(MAKE) cdc-register
	@$(MAKE) cdc-wait
	@$(MAKE) writer RATE=1
	@before=$$($(MAKE) topic-records TOPIC=stream.lesion-activity); \
	$(MAKE) flink-submit-table WINDOW=1m && $(MAKE) flink-submit-datastream WINDOW=1m && $(MAKE) flink-jobs && \
	$(MAKE) topic-wait TOPIC=stream.lesion-activity AFTER=$$before
	@$(MAKE) kafka-tail TOPIC=stream.lesion-activity N=3

stop-stream: ## Stop the stream demo: writer, Flink cluster and jobs (no savepoint), Kafka, Connect, clinic-db
	@$(MAKE) down PROFILE=stream

demo-orchestration: ## Airflow demo: build the job images if needed, one normal lake_batch run, one stopped by GX
	@$(MAKE) reports-dir
	@docker image inspect $(JOB_IMAGE)-$(GIT_SHA) >/dev/null 2>&1 || $(MAKE) spark-image
	@docker image inspect $(FEAST_IMAGE)-$(FEAST_GIT_SHA) >/dev/null 2>&1 || $(MAKE) feast-image
	@docker image inspect $(AIRFLOW_IMAGE) >/dev/null 2>&1 || $(MAKE) airflow-image
	@$(MAKE) up PROFILE=orchestration
	@$(MAKE) feast-registry-setup
	@$(MAKE) feast-apply
	@$(MAKE) airflow-trigger
	@$(MAKE) airflow-unpause
	@$(MAKE) airflow-wait
	@$(MAKE) airflow-fault-demo
	@$(MAKE) airflow-wait
	@$(MAKE) airflow-fault-check
	@$(MAKE) airflow-pause
	@$(MAKE) airflow-runs

stop-orchestration: ## Stop the Airflow demo
	@$(MAKE) down PROFILE=orchestration

demo-features: ## Feature store demo: registry, feast apply, materialise gold into Valkey, an online lookup
	@docker image inspect $(FEAST_IMAGE)-$(FEAST_GIT_SHA) >/dev/null 2>&1 || $(MAKE) feast-image
	@$(MAKE) up PROFILE=features
	@$(MAKE) feast-registry-setup
	@$(MAKE) feast-apply
	@$(MAKE) feast-materialize
	@$(MAKE) feast-online ENTITY=lesion

stop-features: ## Stop the feature store demo
	@$(MAKE) down PROFILE=features

demo-freshen: ## Freshen demo: stream stage plus the feature store; a clinic change reaches Valkey, measured 3 times
	@$(MAKE) up PROFILE=freshen
	@$(MAKE) cdc-setup
	@$(MAKE) cdc-register
	@$(MAKE) cdc-wait
	@$(MAKE) feast-materialize
	@$(MAKE) flink-submit-table WINDOW=1m WATERMARK=1m
	@$(MAKE) writer
	@$(MAKE) freshen-start
	@$(MAKE) freshen-latency RUNS=3

stop-freshen: ## Stop the freshen demo: consumer (offsets committed), writer, push-table upkeep, then the stack
	@$(MAKE) freshen-stop
	@$(MAKE) writer-stop
	@$(MAKE) feast-compact
	@$(MAKE) down PROFILE=freshen

# Mermaid CLI, pinned by digest; it renders docs/diagrams/<name>.mmd to <name>.svg with no network.
MERMAID_IMAGE := minlag/mermaid-cli:12.0.1@sha256:18938e53497376d524e04b1fc0bf7b6d61a491ce9ff7032bb2855d57155acb10
diagrams: ## Render every docs/diagrams/*.mmd to an SVG next to it (pinned Mermaid CLI image, no network)
	@for f in docs/diagrams/*.mmd; do n=$$(basename "$$f" .mmd); \
		docker run --rm --network none -u "$$(id -u):$$(id -g)" -v "$(CURDIR)/docs/diagrams:/data" $(MERMAID_IMAGE) \
			-q -i "/data/$$n.mmd" -o "/data/$$n.svg" -b white || exit 1; \
		echo "rendered docs/diagrams/$$n.svg"; done

check-data:
	@grep -qE '^DP_DATA_DIR=.+' .env 2>/dev/null || { echo "set DP_DATA_DIR in dataplatform/.env (see .env.example)" >&2; exit 1; }

spark-image: ## Build the Spark job image (runtime target: pinned base, jar checksums, job code; no test tools), tag it with the sha
	$(COMPOSE) --profile lake-jobs build spark
	docker tag $(JOB_IMAGE) $(JOB_IMAGE)-$(GIT_SHA)
	@echo "job image tagged $(JOB_IMAGE)-$(GIT_SHA)"

spark-test-image: ## Build the Spark test image (the runtime target plus pytest, hashed)
	docker build -q --target test --build-arg GIT_SHA=$(GIT_SHA) -f spark/Dockerfile -t $(JOB_IMAGE)-test .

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

queries: ## Run the saved bronze queries (01-03); the gold ones (04-07) need the batch stage: make query Q=04_...
	@for q in $(basename $(notdir $(foreach f,$(wildcard trino/queries/*.sql),$(if $(findstring _gold_,$(f)),,$(f))))); do echo "== $$q"; \
		$(TRINO_EXEC) --output-format ALIGNED --file /opt/queries/$$q.sql || exit 1; done

trino-check: ## Run a helper SQL file from trino/checks/, e.g. C=bronze_snapshots
	@test -n "$(C)" || { echo "set C to one of: $(basename $(notdir $(wildcard trino/checks/*.sql)))" >&2; exit 1; }
	$(TRINO_EXEC) --output-format ALIGNED --file /opt/checks/$(C).sql

lake-ls: ## List buckets, sizes, image objects and bronze files with mc, as the MinIO user lake
	$(COMPOSE) run --rm --no-deps --entrypoint bash minio-init /init/ls.sh

trino-shell: ## Open the Trino CLI on catalog lake (lake profile must be up)
	$(COMPOSE) exec trino trino --catalog lake

AIRFLOW_CONSTRAINTS_SHA256 := dbd0a9fe315eab527fe1bca014421bb03e046dc4e8b007e45ed067565f1a3c8e
AIRFLOW_TEST_COMPILE = uv pip compile airflow/requirements-test.in --constraint airflow/constraints-3.12.txt \
	--generate-hashes --python-version 3.12 --python-platform x86_64-manylinux_2_28 --no-header --quiet
lock: ## Re-lock both phase 2 Python environments (uv.lock, flink/uv.lock) and export the image requirements (hashed)
	uv lock --project .
	$(UV_EXPORT) -o spark/requirements.txt
	$(UV_EXPORT_TEST) -o spark/requirements-test.txt
	$(FEAST_UV_EXPORT) -o feast/requirements.txt
	uv lock --project flink
	$(FLINK_UV_EXPORT) -o flink/requirements.txt
	$(FLINK_UV_EXPORT_TEST) -o flink/requirements-test.txt
	$(AIRFLOW_TEST_COMPILE) -o airflow/requirements-test.txt

check-lock: ## Fail when a lock is stale or an image requirements file differs from its lock
	uv lock --project . --check
	@$(UV_EXPORT) | diff -q - spark/requirements.txt >/dev/null \
		|| { echo "spark/requirements.txt differs from uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@$(UV_EXPORT_TEST) | diff -q - spark/requirements-test.txt >/dev/null \
		|| { echo "spark/requirements-test.txt differs from uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@$(FEAST_UV_EXPORT) | diff -q - feast/requirements.txt >/dev/null \
		|| { echo "feast/requirements.txt differs from uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	uv lock --project flink --check
	@$(FLINK_UV_EXPORT) | diff -q - flink/requirements.txt >/dev/null \
		|| { echo "flink/requirements.txt differs from flink/uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@$(FLINK_UV_EXPORT_TEST) | diff -q - flink/requirements-test.txt >/dev/null \
		|| { echo "flink/requirements-test.txt differs from flink/uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@echo "$(AIRFLOW_CONSTRAINTS_SHA256)  airflow/constraints-3.12.txt" | sha256sum -c --quiet - \
		|| { echo "airflow/constraints-3.12.txt is not the official Airflow 3.4.1 / Python 3.12 file" >&2; exit 1; }
	@$(AIRFLOW_TEST_COMPILE) | diff -q - airflow/requirements-test.txt >/dev/null \
		|| { echo "airflow/requirements-test.txt differs from its constraints: run make -C dataplatform lock" >&2; exit 1; }
	@echo "uv.lock, flink/uv.lock, the six requirements files and the Airflow constraints (sha256) are in sync"

test: ## Host tests of the phase 2 code (uv environment dataplatform/.venv); Spark tests are skipped here
	uv run --project . pytest -q

# The same tests inside the Spark test image (the job image plus pytest), plus the Spark ones (Java 17, Iceberg jars,
# local Hadoop catalog in /tmp). This folder is mounted read-only; no cache or bytecode is written into it.
test-image: spark-test-image ## All phase 2 tests inside the Spark test image, Spark tests included (no running services)
	docker run --rm --network none --hostname localhost -v "$(CURDIR):/work:ro" -w /work -e PYTHONDONTWRITEBYTECODE=1 \
		-e PYTHONPATH=/opt/spark/python/lib/pyspark.zip:/opt/spark/python/lib/py4j-0.10.9.9-src.zip \
		--entrypoint python $(JOB_IMAGE)-test -m pytest -q -p no:cacheprovider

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

# ---------------------------------------------------------------- stream stage (docs/stream-design.md)
# Window size and watermark delay of both Flink jobs (5m / 1m by default; WINDOW=1m WATERMARK=15s for the video).
WINDOW ?= 5m
WATERMARK ?= 1m
# Continuous writer: visits per second, random seed, extra arguments (e.g. WRITER_EXTRA="--late-fraction 0.1").
RATE ?= 1
SEED ?= 2026
STEPS ?= 60
WRITER_EXTRA ?=
TOPIC ?= cdc.clinic.lesion_observations
N ?= 5
FLINK_IMAGE := milk10k-data/flink:2.3.1-py3.12
FLINK_EXEC = $(COMPOSE) exec -T flink-jobmanager /opt/flink/bin/flink
FLINK_JOBS := /opt/dataplatform/flink/jobs
JOB_ARGS = --window $(WINDOW) --watermark $(WATERMARK)
TOOLS_RUN = $(COMPOSE) --profile stream-jobs run --rm --no-deps stream-tools
KAFKA_BIN = $(COMPOSE) exec -T kafka /opt/kafka/bin
BOOTSTRAP := --bootstrap-server kafka:19092
CONNECT_URL := http://localhost:8083/connectors/clinic-cdc
CONNECT_CURL = $(COMPOSE) exec -T connect curl -sS
REGISTRY_CURL = $(COMPOSE) exec -T schema-registry curl -sS
CCOMPAT := http://localhost:8080/apis/ccompat/v7

.PHONY: flink-image flink-test-image cdc-setup wal-check cdc-register cdc-status cdc-config cdc-reset writer writer-run \
	writer-stop writer-logs kafka-topics kafka-lag kafka-tail registry-subjects registry-reject-demo registry-restart-check \
	flink-submit-table flink-submit-datastream flink-jobs flink-stop stream-replay-test test-flink stream-stats

flink-image: ## Build the Flink image (Flink digest, two pinned jars, Python 3.12 + hashed PyFlink lock)
	$(COMPOSE) --profile stream build flink-jobmanager

flink-test-image: ## Build the Flink test image (the runtime image plus pytest; the runtime image has no pytest)
	docker build -q --target test -t $(FLINK_IMAGE)-test flink

cdc-setup: ## CDC role, grants, replica identity and publication on the running clinic-db (idempotent)
	$(COMPOSE) exec -T clinic-db bash /docker-entrypoint-initdb.d/03-cdc.sh

wal-check: ## Show wal_level, the publication, replica identities, the replication slot and the CDC role (no secrets)
	@$(COMPOSE) exec -T clinic-db sh -c 'psql -U "$$POSTGRES_USER" -d clinic -q -X -f -' < clinic-db/cdc-check.sql

cdc-register: ## Create or update the Debezium connector from connect/clinic-cdc.json (PUT, idempotent)
	@$(CONNECT_CURL) -o /dev/null -w 'connector clinic-cdc: HTTP %{http_code}\n' -X PUT -H 'Content-Type: application/json' \
		--data-binary @- $(CONNECT_URL)/config < connect/clinic-cdc.json

cdc-wait: ## Wait until the connector and its task are RUNNING (up to 2 min)
	@for i in $$(seq 1 24); do \
		s=$$($(CONNECT_CURL) $(CONNECT_URL)/status 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); \
			print(d["connector"]["state"], *[t["state"] for t in d["tasks"]])' 2>/dev/null); \
		[ "$$s" = "RUNNING RUNNING" ] && { echo "connector clinic-cdc: RUNNING"; exit 0; }; sleep 5; done; \
	echo "connector not RUNNING after 2 min (make -C dataplatform cdc-status)" >&2; exit 1

cdc-status: ## Connector and task state
	@$(CONNECT_CURL) $(CONNECT_URL)/status | python3 -m json.tool

cdc-config: ## The connector config as Connect stores it (the CDC account shows as ${env:...} placeholders)
	@$(CONNECT_CURL) $(CONNECT_URL)/config | python3 -m json.tool | grep -E '"database\.|"snapshot|"transforms|"publication'

cdc-reset: ## Stop and delete the connector, its offsets and the replication slot (CDC restarts from now)
	-@$(CONNECT_CURL) -o /dev/null -X PUT $(CONNECT_URL)/stop; sleep 3
	-@$(CONNECT_CURL) -o /dev/null -X DELETE $(CONNECT_URL)/offsets
	-@$(CONNECT_CURL) -o /dev/null -X DELETE $(CONNECT_URL)
	@$(COMPOSE) exec -T clinic-db sh -c 'psql -U "$$POSTGRES_USER" -d clinic -qAtX -c \
		"SELECT '"'"'slot dropped: '"'"' || pg_drop_replication_slot(slot_name)::text FROM pg_replication_slots WHERE slot_name = '"'"'clinic_cdc_slot'"'"'"'

writer: check-data ## Start the continuous writer in the background (RATE visits/s, SEED, WRITER_EXTRA)
	WRITER_ARGS="--rate $(RATE) --seed $(SEED) $(WRITER_EXTRA)" $(COMPOSE) --profile stream-jobs up -d --no-deps clinic-writer

writer-run: check-data ## Run the writer in the foreground for STEPS visits, then print its summary
	$(COMPOSE) --profile stream-jobs run --rm --no-deps clinic-writer --rate $(RATE) --seed $(SEED) --max-steps $(STEPS) $(WRITER_EXTRA)

writer-stop: ## Stop the background writer (it finishes the current visit and prints a summary)
	$(COMPOSE) --profile stream-jobs stop clinic-writer
	@$(COMPOSE) --profile stream-jobs logs --no-log-prefix --tail 2 clinic-writer

writer-logs: ## Last lines of the background writer
	@$(COMPOSE) --profile stream-jobs logs --no-log-prefix --tail 5 clinic-writer

kafka-topics: ## Partitions, replication and retention of every topic (internal topics excluded)
	@$(KAFKA_BIN)/kafka-topics.sh $(BOOTSTRAP) --describe --exclude-internal | grep -E '^Topic:' \
		| sed -E 's/TopicId: [^ ]+\s+//; s/\t+/  /g'

GROUPS ?= ^flink-
kafka-lag: ## Lag of the consumer groups matching GROUPS (regex; default the Flink jobs): committed offset vs log end
	@groups=$$($(KAFKA_BIN)/kafka-consumer-groups.sh $(BOOTSTRAP) --list 2>/dev/null | grep -E '$(GROUPS)' | sort); \
	test -n "$$groups" || { echo "no consumer group matches $(GROUPS)"; exit 0; }; \
	printf '%-24s %-32s %9s %10s %10s %6s\n' GROUP TOPIC PARTITION COMMITTED LOG-END LAG; \
	for g in $$groups; do $(KAFKA_BIN)/kafka-consumer-groups.sh $(BOOTSTRAP) --describe --group $$g 2>/dev/null \
		| awk -v g=$$g '$$1 == g {printf "%-24s %-32s %9s %10s %10s %6s\n", $$1, $$2, $$3, $$4, $$5, $$6}'; done

OP ?=
topic-records: ## Number of records in TOPIC (sum of the partitions' end offsets)
	@$(KAFKA_BIN)/kafka-get-offsets.sh $(BOOTSTRAP) --topic $(TOPIC) 2>/dev/null | awk -F: '{s += $$3} END {print s + 0}'

topic-wait: ## Wait until TOPIC has more than AFTER records (WAIT_MINUTES, default 6)
	@end=$$((SECONDS + $(or $(WAIT_MINUTES),6) * 60)); \
	until [ "$$($(MAKE) topic-records TOPIC=$(TOPIC))" -gt "$(or $(AFTER),0)" ]; do \
		[ $$SECONDS -lt $$end ] || { echo "no new record in $(TOPIC) after $(or $(WAIT_MINUTES),6) min" >&2; exit 1; }; \
		sleep 10; done; echo "$(TOPIC): new records after $$((SECONDS - end + $(or $(WAIT_MINUTES),6) * 60)) s"

kafka-tail: ## Decode the last N records of TOPIC with the registry (key, partition, offset, value); OP=c|u|d filters CDC events
	@$(TOOLS_RUN) /opt/dataplatform/flink/tools/tail.py --topic $(TOPIC) --last $(N) $(if $(OP),--op $(OP),)

registry-subjects: ## Subjects, versions and the global compatibility rule (Confluent-compatible API)
	@echo "global rule: $$($(REGISTRY_CURL) $(CCOMPAT)/config)"
	@for s in $$($(REGISTRY_CURL) $(CCOMPAT)/subjects | python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin)))'); do \
		echo "$$s versions $$($(REGISTRY_CURL) $(CCOMPAT)/subjects/$$s/versions)"; done

registry-reject-demo: ## Show that an incompatible change of a CDC value schema is rejected (HTTP 409); nothing is changed
	@$(TOOLS_RUN) /opt/dataplatform/flink/tools/reject_demo.py cdc.clinic.lesion_observations-value

registry-restart-check: ## Restart the registry, then show the subjects and decode old CDC records again
	$(COMPOSE) restart schema-registry
	@until $(REGISTRY_CURL) -f -o /dev/null http://localhost:9000/health/ready 2>/dev/null; do sleep 2; done
	@$(MAKE) registry-subjects
	@$(MAKE) kafka-tail TOPIC=$(TOPIC) N=$(N)

flink-submit-table: ## Submit the Table API job (lesion activity windows) (WINDOW, WATERMARK; SAVEPOINT= to resume)
	$(FLINK_EXEC) run -d $(if $(SAVEPOINT),-s $(SAVEPOINT),) -pyfs $(FLINK_JOBS) -py $(FLINK_JOBS)/lesion_activity.py $(JOB_ARGS)

flink-submit-datastream: ## Submit the DataStream API job (patient visits, late side output) (WINDOW, WATERMARK; SAVEPOINT=)
	$(FLINK_EXEC) run -d $(if $(SAVEPOINT),-s $(SAVEPOINT),) -pyfs $(FLINK_JOBS) -py $(FLINK_JOBS)/patient_visits.py $(JOB_ARGS)

flink-jobs: ## List the jobs of the session cluster
	@$(FLINK_EXEC) list -a 2>/dev/null | grep -E ' : |Running|Scheduled|Terminated|No ' || true

flink-metrics: ## Running jobs: records in/out per vertex and late records dropped (Flink REST)
	@$(TOOLS_RUN) /opt/dataplatform/flink/tools/job_metrics.py 2>&1 | grep -vE 'Container'

flink-stop: ## Stop JOB (job id from flink-jobs) with a savepoint in the flink-data volume
	@test -n "$(JOB)" || { echo "set JOB to a job id (make flink-jobs)" >&2; exit 1; }
	$(FLINK_EXEC) stop $(JOB)

stream-replay-test: ## Out-of-order replay of a fixed event list through both jobs, compared with the reference model
	@bash flink/tests/replay.sh

test-flink: flink-test-image ## PyFlink unit tests in the Flink test image (local mini cluster; no running services)
	docker run --rm --network none --hostname localhost -v "$(CURDIR)/flink:/opt/dataplatform/flink:ro" \
		-w /opt/dataplatform/flink $(FLINK_IMAGE)-test python -m pytest -q -p no:cacheprovider tests

DURATION ?= 120
stream-stats: stats
stats: ## Sample docker stats (project and Airflow job containers) every 5 s for DURATION s; max per service and total
	@python3 tools/sample_stats.py --project $(PROJECT) --seconds $(DURATION)

# ---------------------------------------------------------------- orchestration (docs/orchestration-design.md)
.PHONY: airflow-secrets airflow-image airflow-test-image test-dags test-dags-kubernetes airflow-trigger airflow-fault-demo airflow-fault-check airflow-runs \
	airflow-tasks airflow-log airflow-pause airflow-unpause snapshot-report docker-api-check stats \
	jenkins-phase2-lint jenkins-phase2-register jenkins-phase2-build jenkins-phase2-status \
	jenkins-main-oneoff-register jenkins-main-oneoff-build jenkins-main-oneoff-status jenkins-main-oneoff-delete
AIRFLOW_EXEC = $(COMPOSE) exec -T airflow-scheduler
RUN ?=
TASK ?= snapshot_report
TRY ?= 1

airflow-secrets: ## Fill the missing Airflow secrets in .env with random values (names printed, values never)
	@python3 tools/airflow_secrets.py .env

airflow-image: ## Build the Airflow image (slim 3.4.1 digest + Docker and PostgreSQL providers, official constraints)
	docker build -t $(AIRFLOW_IMAGE) airflow

airflow-test-image: ## Build the Airflow test image (adds pytest, hashed)
	docker build --target test -t $(AIRFLOW_IMAGE)-test airflow

# DAG import and integrity tests in the Airflow test image, without network and without any running service.
test-dags: airflow-test-image ## DAG import and integrity tests in the Airflow test image (--network none)
	docker run --rm --network none -v "$(CURDIR)/airflow:/opt/dataplatform/airflow:ro" -w /opt/dataplatform/airflow \
		-e PYTHONDONTWRITEBYTECODE=1 -e AIRFLOW_HOME=/tmp/airflow-home -e AIRFLOW__CORE__LOAD_EXAMPLES=False \
		-e DP_JOB_IMAGE=$(JOB_IMAGE)-test -e DP_FEAST_IMAGE=$(FEAST_IMAGE)-test --entrypoint python $(AIRFLOW_IMAGE)-test -m pytest -q -p no:cacheprovider tests

# The same tests plus those of the Kubernetes runner, in the kubernetes target with pytest (DP_RUNNER=kubernetes).
test-dags-kubernetes: ## DAG tests with DP_RUNNER=kubernetes in the kubernetes image target plus pytest (--network none)
	docker build --target kubernetes-test -t $(AIRFLOW_IMAGE)-kubernetes-test airflow
	docker run --rm --network none -v "$(CURDIR)/airflow:/opt/dataplatform/airflow:ro" -w /opt/dataplatform/airflow \
		-e PYTHONDONTWRITEBYTECODE=1 -e AIRFLOW_HOME=/tmp/airflow-home -e AIRFLOW__CORE__LOAD_EXAMPLES=False \
		-e DP_JOB_IMAGE=$(JOB_IMAGE)-test -e DP_FEAST_IMAGE=$(FEAST_IMAGE)-test --entrypoint python \
		$(AIRFLOW_IMAGE)-kubernetes-test -m pytest -q -p no:cacheprovider tests/test_kubernetes_runner.py

airflow-unpause: ## Turn on the daily schedule of lake_batch (the scheduler then starts the last complete day's run)
	$(AIRFLOW_EXEC) airflow dags unpause lake_batch

airflow-pause: ## Turn off the schedule of lake_batch again
	$(AIRFLOW_EXEC) airflow dags pause lake_batch

airflow-trigger: ## Trigger a normal lake_batch run for DATASET (the DAG must be unpaused to run)
	$(AIRFLOW_EXEC) airflow dags trigger lake_batch --conf '{"dataset_id": "$(DATASET)", "gx_demo_faults": false}'

airflow-fault-demo: ## Trigger a lake_batch run that the GX gate stops (gate on a faulty copy; real silver untouched)
	$(AIRFLOW_EXEC) airflow dags trigger lake_batch --run-id fault_demo__$(shell date -u +%Y%m%dT%H%M%SZ) \
		--conf '{"dataset_id": "$(DATASET)", "gx_demo_faults": true}'

# The run id comes from the JSON list of runs; the task states of that run go to the same checker.
airflow-fault-check: ## Fail unless the newest fault-demo run stopped at gx_gate (nothing after it ran; clean-up done)
	@run=`$(AIRFLOW_EXEC) airflow dags list-runs lake_batch -o json | python3 tools/fault_run_check.py latest-run` \
		&& echo "run $$run" \
		&& $(AIRFLOW_EXEC) airflow tasks states-for-dag-run lake_batch "$$run" -o json \
		| python3 tools/fault_run_check.py states

airflow-wait: ## Wait until no lake_batch run is queued or running (WAIT_MINUTES, default 40)
	@end=$$((SECONDS + $(or $(WAIT_MINUTES),40) * 60)); sleep 10; \
	while $(AIRFLOW_EXEC) airflow dags list-runs lake_batch -o plain 2>/dev/null | grep -qwE 'queued|running'; do \
		[ $$SECONDS -lt $$end ] || { echo "lake_batch runs still active after $(or $(WAIT_MINUTES),40) min" >&2; exit 1; }; \
		sleep 15; done

airflow-runs: ## List the runs of lake_batch with their states
	$(AIRFLOW_EXEC) airflow dags list-runs lake_batch -o table

airflow-tasks: ## Task states of one run: RUN=<run id from airflow-runs>
	@test -n "$(RUN)" || { echo "set RUN to a run id (make -C dataplatform airflow-runs)" >&2; exit 1; }
	$(AIRFLOW_EXEC) airflow tasks states-for-dag-run lake_batch '$(RUN)' -o table

airflow-log: ## Print one task's log: RUN=<run id> TASK=<task id, default snapshot_report> TRY=<attempt, default 1>
	@test -n "$(RUN)" || { echo "set RUN to a run id (make -C dataplatform airflow-runs)" >&2; exit 1; }
	@$(AIRFLOW_EXEC) python /opt/airflow/dags/dp_common/show_log.py lake_batch '$(RUN)' '$(TASK)' '$(TRY)'

snapshot-report: ## Current snapshot id of every silver and gold table and their digest (read-only; lake profile up)
	$(SPARK_RUN) /opt/dataplatform/jobs/snapshot_report.py

docker-api-check: ## Prove the Docker API proxy allows the operator's calls and refuses exec, pull and other mounts
	@$(AIRFLOW_EXEC) python - < tools/docker_api_check.py

# Jenkins job for the phase2 branch (ci/README.md): registered through the Jenkins REST API with JENKINS_USER and
# JENKINS_API_TOKEN from .env; no phase 1 file is changed. Jenkins runs on demand (make ci-up at the repo root).
JENKINS_URL ?= http://127.0.0.1:8081
export JENKINS_URL
jenkins-phase2-lint: ## Validate ci/Jenkinsfile with the Jenkins declarative linter
	@ci/jenkins_job.sh lint
jenkins-phase2-register: ## Create or update the Jenkins job milk10k-phase2 (polls the phase2 branch on GitHub)
	@ci/jenkins_job.sh register
jenkins-phase2-build: ## Start a build of milk10k-phase2
	@ci/jenkins_job.sh build
jenkins-phase2-status: ## Result of the last milk10k-phase2 build
	@ci/jenkins_job.sh status

# One-off job milk10k-main-ci-oneoff: the main project's Jenkinsfile, unchanged, at SHA (full 40 characters); see
# docs/finish-plan.md section 8 for the order of the steps. Register, build, read the status, then delete it.
jenkins-main-oneoff-register: ## Create the one-off job of the main project's Jenkinsfile at SHA=<full commit sha>
	@ci/jenkins_job.sh oneoff-register "$(SHA)"

jenkins-main-oneoff-build: ## Start the one-off build (DEPLOY_GKE=false: the GKE deploy stage is skipped)
	@ci/jenkins_job.sh oneoff-build

jenkins-main-oneoff-status: ## Result of the one-off build
	@ci/jenkins_job.sh oneoff-status

jenkins-main-oneoff-delete: ## Delete the one-off job (right after its run)
	@ci/jenkins_job.sh oneoff-delete

# ---------------------------------------------------------------- feature store (docs/feature-store-design.md)
.PHONY: feast-secrets feast-image feast-registry-setup feast-apply feast-plan feast-objects feast-materialize \
	feast-online feast-training-set test-feast test-feast-imports feast-compact feast-snapshots freshen-start freshen-stop freshen-logs \
	freshen-latency freshen-verify freshen-restart-check freshen-replay-check
FEAST_RUN = $(COMPOSE) --profile features-jobs run --rm --no-deps feast-tools
FEAST_JOBS := /opt/dataplatform/feature_repo/jobs
FEAST_SUBMIT = $(COMPOSE) --profile features-jobs run --rm --no-deps --entrypoint /opt/spark/bin/spark-submit feast-tools
FEAST_CLI = $(COMPOSE) --profile features-jobs run --rm --no-deps --entrypoint feast feast-tools
ENTITY ?= lesion
ID ?=
RUNS ?= 3

feast-secrets: ## Fill the missing feature store secrets in .env (registry account, Valkey password); names printed only
	@python3 tools/airflow_secrets.py .env feast

feast-image: ## Build the Feast image (Java 17 runtime, Spark install, lake jars, hashed Feast lock) and tag it with the sha
	$(COMPOSE) --profile features-jobs build feast-tools
	docker tag $(FEAST_IMAGE) $(FEAST_IMAGE)-$(FEAST_GIT_SHA)
	@echo "Feast image tagged $(FEAST_IMAGE)-$(FEAST_GIT_SHA)"

feast-registry-setup: ## Create the registry role and database on the running catalog-db (idempotent; no secret printed)
	$(COMPOSE) exec -T catalog-db bash /docker-entrypoint-initdb.d/02-feast-registry.sh
	@$(COMPOSE) exec -T catalog-db sh -c 'PGPASSWORD="$$FEAST_REGISTRY_DB_PASSWORD" psql -h 127.0.0.1 -U "$$FEAST_REGISTRY_DB_USER" \
		-d iceberg_catalog -qAt -c "SELECT 1" 2>&1' | grep -oE 'permission denied for database "[a-z_]+"' \
		| sed 's/^/registry role on the Iceberg catalog database: /'

feast-apply: ## Create the push table if missing, then feast apply (features or orchestration profile up)
	$(FEAST_SUBMIT) $(FEAST_JOBS)/push_table.py create
	$(FEAST_SUBMIT) $(FEAST_JOBS)/source_tables.py
	$(FEAST_CLI) apply
	@$(MAKE) feast-objects

feast-plan: ## feast plan: what apply would change (nothing after an apply)
	$(FEAST_CLI) plan

feast-objects: ## The objects in the registry (entities, data sources, feature views)
	@$(FEAST_CLI) entities list
	@$(FEAST_CLI) data-sources list
	@$(FEAST_CLI) feature-views list

feast-materialize: ## Materialise the three gold views into Valkey up to now (incremental; the Airflow task runs the same)
	$(FEAST_RUN) $(FEAST_JOBS)/materialize.py

feast-online: ## Online lookup: ENTITY=image|lesion|patient ID=<key> (no ID: three sample keys from gold)
	@$(FEAST_RUN) $(FEAST_JOBS)/online.py --entity $(ENTITY) $(if $(ID),--id $(ID),)

# Training-set lineage (docs/extensions-design.md §3): build in the Feast image (features profile up, gold built),
# then log the manifest to the main project's MLflow store with its venv (`make mlflow-import` at the repo root
# creates both). Only the experiment milk10k-training-set-lineage is written; the other experiments are checked.
MLFLOW_PY := ../artifacts/mlflow/.venv/bin/python
MLFLOW_STORE := ../artifacts/mlflow/mlflow.db
TRAINING_RUN = $(COMPOSE) --profile features-jobs run --rm --no-deps feast-training

.PHONY: training-set training-set-verify mlflow-fingerprint
training-set: reports-dir ## Build the training set (labels + Feast retrieval), then log its lineage run to MLflow
	@test -x $(MLFLOW_PY) || { echo "no MLflow venv: run make mlflow-import at the repository root first" >&2; exit 2; }
	@dir=$$(sed -n 's/^DP_REPORTS_DIR=//p' .env); mkdir -p "$$dir/training_sets"
	$(TRAINING_RUN) $(FEAST_JOBS)/training_set.py
	@dir=$$(sed -n 's/^DP_REPORTS_DIR=//p' .env); \
		$(MLFLOW_PY) lineage/log_to_mlflow.py --store $(MLFLOW_STORE) --manifest "$$dir/training_sets/latest.json"

training-set-verify: ## The last two lineage runs: same snapshots must give the same content hash
	@$(MLFLOW_PY) lineage/log_to_mlflow.py --store $(MLFLOW_STORE) --verify

mlflow-fingerprint: ## Row count and sha256 of the main project's MLflow experiments (all but the lineage one)
	@$(MLFLOW_PY) lineage/log_to_mlflow.py --store $(MLFLOW_STORE) --fingerprint

test-feast: ## Point-in-time tests in the Feast image against the lake (fixture tables in lake.feast_test, dropped after)
	$(COMPOSE) --profile features-jobs run --rm --no-deps -e PYTHONDONTWRITEBYTECODE=1 feast-tools \
		-m pytest -q -p no:cacheprovider -s tests

test-feast-imports: ## Every feature_repo/jobs script imports in the Feast image (no service needed)
	$(COMPOSE) --profile features-jobs run --rm --no-deps -e PYTHONDONTWRITEBYTECODE=1 feast-tools \
		-m pytest -q -p no:cacheprovider tests/test_job_imports.py

EXPIRE_MINUTES ?= 60
KEEP_SNAPSHOTS ?= 5
feast-compact: ## Push table upkeep: rewrite small files, expire snapshots older than EXPIRE_MINUTES (keep KEEP_SNAPSHOTS)
	@$(FEAST_SUBMIT) $(FEAST_JOBS)/push_table.py compact --older-than-minutes $(EXPIRE_MINUTES) \
		--retain-last $(KEEP_SNAPSHOTS) 2>&1 | grep -vE 'WARN|incubator|Container'
	@$(MAKE) feast-snapshots

feast-snapshots: ## Snapshots, data files and rows of the push table lake.stream.lesion_activity
	@$(FEAST_SUBMIT) $(FEAST_JOBS)/push_table.py stats 2>&1 | grep -vE 'WARN|incubator|Container'

FRESHEN = $(COMPOSE) --profile freshen-jobs
freshen-start: ## Start the freshen consumer (stream.lesion-activity -> Feast push, online and offline); freshen profile up
	$(FRESHEN) up -d --no-deps feast-freshen

freshen-stop: ## Stop the freshen consumer (it finishes the current batch and commits its offsets)
	$(FRESHEN) stop feast-freshen

freshen-logs: ## Last lines of the freshen consumer
	@$(FRESHEN) logs --no-log-prefix --tail 15 feast-freshen

freshen-latency: ## Marker test: a CDC update -> Flink window -> consumer -> Valkey, RUNS times; then the offline check
	@$(COMPOSE) --profile features-jobs run --rm --no-deps feast-latency --runs $(RUNS)

freshen-verify: ## Topic vs stores: every lesion's last window is the online value; offline rows, duplicates, retrieval
	@$(FEAST_RUN) $(FEAST_JOBS)/verify.py

freshen-restart-check: ## Stop the consumer for 90 s while the writer runs, start it again, then freshen-verify
	@$(MAKE) freshen-stop
	@echo "consumer stopped; windows keep arriving in Kafka for 90 s"; sleep 90
	@$(MAKE) freshen-start
	@echo "consumer started; waiting 60 s for it to catch up"; sleep 60
	@$(MAKE) kafka-lag GROUPS=feast-freshen
	@$(MAKE) freshen-verify

REPLAY ?= 100
freshen-replay-check: ## Replay: stop the consumer, move its offsets back REPLAY records per partition, start, then verify
	@$(MAKE) freshen-stop
	@$(KAFKA_BIN)/kafka-consumer-groups.sh $(BOOTSTRAP) --group feast-freshen --topic stream.lesion-activity \
		--reset-offsets --shift-by -$(REPLAY) --execute | awk 'NR > 1 && NF {print "offset moved back:", $$2, $$3, $$4}'
	@$(MAKE) freshen-start
	@echo "consumer started; waiting 30 s for the replay"; sleep 30
	@$(MAKE) freshen-verify

# --- GKE images with Cloud Build (docs/gke-design.md, docs/gke-runbook.md) -------------------------------------------
# The images for GKE are built and pushed by Cloud Build from the committed tree; nothing is uploaded from the laptop
# but the build contexts (.gcloudignore, about 0.5 MB). The project comes from the gcloud configuration; the staging
# bucket is the landing bucket of the kept Terraform root, so `gcloud builds submit` creates no bucket of its own.
.PHONY: cloud-build cloud-build-check cloud-build-files
CLOUD_REGION ?= us-central1
CLOUD_REPO ?= milk10k-data
IMAGES ?= spark flink feast airflow
CLOUD_SHA = $(shell git rev-parse --short=7 HEAD)
CLOUD_PROJECT = $(shell gcloud config get-value project 2>/dev/null)
CLOUD_BUILD_SA = dp-cloud-build@$(CLOUD_PROJECT).iam.gserviceaccount.com

# Prediction drift demo (docs/extensions-design.md §2): the main project's API with PREDICTION_EVENTS on (a derived
# image with confluent-kafka), its Prometheus and Grafana; here Kafka, the Flink session cluster and the drift
# exporter (profile drift, compose/serving-events.yaml). Order: drift-api, drift-up, drift-submit, drift-load;
# drift-down stops both. Nothing else may run (memory budget, §2.7).
API_EVENTS_TAG := $(shell git rev-parse --short HEAD)
DRIFT_COMPOSE = docker compose -p $(PROJECT) -f compose/compose.yaml -f compose/serving-events.yaml $(ENV_FILE) --profile drift
MAIN_COMPOSE = API_EVENTS_TAG=$(API_EVENTS_TAG) docker compose --project-directory .. -f ../compose.yaml \
	-f compose/api-events.override.yaml
PHASE_MINUTES ?= 10
DRIFT_JOB_ARGS ?=

.PHONY: api-events-image drift-api drift-up drift-submit drift-load drift-down
api-events-image: ## The main project's API image from serving/ at HEAD, plus confluent-kafka (events/api.Dockerfile)
	docker build -q -t milk10k-api:$(API_EVENTS_TAG) ../serving
	docker build -q --build-arg BASE=milk10k-api:$(API_EVENTS_TAG) -f events/api.Dockerfile \
		-t milk10k-api-events:$(API_EVENTS_TAG) events

drift-api: ## Start the main project's api (events on), prometheus and grafana (no Jaeger, no exporters)
	@docker image inspect milk10k-api-events:$(API_EVENTS_TAG) >/dev/null 2>&1 || { echo "run make api-events-image first" >&2; exit 1; }
	$(MAIN_COMPOSE) up -d --no-deps --wait api prometheus grafana

drift-up: ## Kafka, the Flink session cluster and the drift exporter (needs drift-api: its network)
	@docker network inspect milk10k_monitoring >/dev/null 2>&1 || { echo "run make drift-api first (network milk10k_monitoring)" >&2; exit 1; }
	$(DRIFT_COMPOSE) up -d --wait kafka kafka-init flink-jobmanager flink-taskmanager drift-exporter

drift-submit: ## Submit the Flink job prediction-drift (DRIFT_JOB_ARGS=--from-earliest for the replay variant)
	$(DRIFT_COMPOSE) exec -T flink-jobmanager /opt/flink/bin/flink run -d -pyfs $(FLINK_JOBS) \
		-py $(FLINK_JOBS)/prediction_drift.py $(DRIFT_JOB_ARGS)

drift-load: ## Load generator: PHASE_MINUTES of MILK10k test lesions, then of HAM10000 images (MILK10K_DATA_DIR)
	@test -n "$(MILK10K_DATA_DIR)" || { echo "set MILK10K_DATA_DIR to the prepared MILK10k dataset" >&2; exit 1; }
	@data=$$(sed -n 's/^DP_DATA_DIR=//p' .env); reports=$$(sed -n 's/^DP_REPORTS_DIR=//p' .env); \
		DP_DATA_DIR="$$data" MILK10K_DATA_DIR="$(MILK10K_DATA_DIR)" uv run --project . python events/loadgen.py \
		--phase reference-like --minutes $(PHASE_MINUTES) --phase shifted --minutes $(PHASE_MINUTES) \
		--summary "$$reports/drift-demo.json"

drift-down: ## Stop the drift demo: this project's drift services, then the main project's services
	$(DRIFT_COMPOSE) down
	$(MAIN_COMPOSE) down

# Image scan (docs/extensions-design.md §4): Trivy pinned by digest, 1 GiB limit, databases in the volume trivy-cache.
# SCAN_FAIL_ON=none reports only (the first baseline); SCAN_FAIL_ON=critical fails on fixable CRITICAL findings
# that are not accepted in ci/trivyignore.yaml. Exit 3 = an image is not built (UNSTABLE in Jenkins).
TRIVY_IMAGE := aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
MINIO_IMAGE := $(shell sed -n 's/^x-minio-image: &minio-image //p' compose/compose.yaml)
DEBEZIUM_IMAGE := $(shell grep -om1 'quay.io/debezium/connect:[^ ]*' compose/compose.yaml)
KAFKA_IMAGE := $(shell grep -om1 'apache/kafka@sha256:[0-9a-f]*' compose/compose.yaml)
APICURIO_IMAGE := $(shell grep -om1 'apicurio/apicurio-registry@sha256:[0-9a-f]*' compose/compose.yaml)
SCAN_DIR ?= reports/trivy
SCAN_FAIL_ON ?= none

.PHONY: scan-images
scan-images: ## Trivy scan of our four images and the pinned MinIO, Debezium, Kafka and Apicurio images (reports in SCAN_DIR)
	@for v in "MinIO=$(MINIO_IMAGE)" "Debezium=$(DEBEZIUM_IMAGE)" "Kafka=$(KAFKA_IMAGE)" "Apicurio=$(APICURIO_IMAGE)"; do \
		test -n "$${v#*=}" || { echo "$${v%%=*} image not found in compose/compose.yaml" >&2; exit 2; }; done
	uv run --project . python tools/scan_images.py --trivy $(TRIVY_IMAGE) --out $(SCAN_DIR) --fail-on $(SCAN_FAIL_ON) \
		--image spark=$(JOB_IMAGE) --image flink=$(FLINK_IMAGE) --image feast=$(FEAST_IMAGE) \
		--image airflow=$(AIRFLOW_IMAGE) --remote minio=$(MINIO_IMAGE) --remote debezium=$(DEBEZIUM_IMAGE) \
		--remote kafka=$(KAFKA_IMAGE) --remote apicurio=$(APICURIO_IMAGE)

cloud-build-check: ## Check the Cloud Build configs offline (pinned builder, targets, tags, substitutions)
	uv run --project . python tools/check_cloudbuild.py

cloud-build-files: ## List what cloud-build would upload (gcloud reads .gcloudignore; no Google call) and its size
	@gcloud meta list-files-for-upload . | sort
	@gcloud meta list-files-for-upload . | xargs -d '\n' du -cb | tail -1 | awk '{print "upload:", $$1, "bytes"}'

cloud-build: cloud-build-check ## Build and push IMAGES (spark flink feast airflow) with Cloud Build, tagged with HEAD's sha
	@test -z "$$(git status --porcelain -- .)" || { echo "commit first: Cloud Build gets the committed tree" >&2; exit 1; }
	@test -n "$(CLOUD_PROJECT)" || { echo "no gcloud project set: see docs/gke-runbook.md" >&2; exit 1; }
	@for image in $(IMAGES); do \
		echo "cloud build: $$image at $(CLOUD_SHA)"; \
		gcloud builds submit --region=$(CLOUD_REGION) --config=cloudbuild/$$image.yaml \
			--substitutions=_REGION=$(CLOUD_REGION),_REPO=$(CLOUD_REPO),_GIT_SHA=$(CLOUD_SHA) \
			--service-account=projects/$(CLOUD_PROJECT)/serviceAccounts/$(CLOUD_BUILD_SA) \
			--gcs-source-staging-dir=gs://$(CLOUD_PROJECT)-dp-landing/cloud-build-source . || exit 1; \
	done

.PHONY: gke-lake-size
gke-lake-size: ## Full-set lake size: gcloud storage du of raw/ and warehouse/ in the lake bucket (bytes, GB, GiB)
	python3 deploy/scripts/lake_size.py

.PHONY: gke-leftover-check
gke-leftover-check: ## List every billable resource type in the gcloud project; exit 1 on anything but the kept resources
	python3 deploy/scripts/leftover_check.py --region $(CLOUD_REGION)

.PHONY: gke-helm-check
AIRFLOW_CHART_VERSION := 1.22.0
FLINK_OPERATOR_VERSION := 1.16.1
FLINK_OPERATOR_REPO := https://downloads.apache.org/flink/flink-kubernetes-operator-$(FLINK_OPERATOR_VERSION)/
gke-helm-check: ## Render the Airflow and Flink operator charts with their values in deploy/helm (downloads the charts; installs nothing)
	@helm template airflow airflow --repo https://airflow.apache.org --version $(AIRFLOW_CHART_VERSION) \
		-f deploy/helm/airflow-values.yaml > /dev/null && echo "airflow chart $(AIRFLOW_CHART_VERSION): renders"
	@helm template airflow airflow --repo https://airflow.apache.org --version $(AIRFLOW_CHART_VERSION) \
		-f deploy/helm/airflow-values.yaml | awk '/^kind: (Deployment|StatefulSet|Job)/{k=$$2} /^  name: /{if(k){print "  " k, $$2; k=""}}'
	@helm template flink-kubernetes-operator flink-kubernetes-operator --repo $(FLINK_OPERATOR_REPO) \
		--version $(FLINK_OPERATOR_VERSION) -n flink-operator -f deploy/helm/flink-operator.yaml > /dev/null \
		&& echo "flink-kubernetes-operator chart $(FLINK_OPERATOR_VERSION): renders"

# ---------------------------------------------------------------- multi-source (docs/multi-source.md)
# Sources, adapters and the shared taxonomy: reference/sources.csv, reference/taxonomy_map.csv, spark/jobs/sources/.
# The jobs run in service spark-sources: the spark service plus the main project's MILK10k folder, read-only. Inputs
# under DP_DATA_DIR: the snapshot metadata (isic_archive_snapshot/ISIC_metadata.parquet) and the collection lists.
.PHONY: check-milk10k check-sources-input fetch-collections bronze-sources silver-sources gx-sources source-image-stats source-image-hashes \
	source-dedup gold-sources feast-materialize-sources data-cards-docs demo-multi-source stop-multi-source
# 2 GiB of driver heap (local mode: driver and executor in one JVM) inside the service's 3 GiB limit.
SOURCES_RUN = $(COMPOSE) run --rm --no-deps spark-sources /opt/spark/bin/spark-submit --driver-memory 2g
SNAPSHOT_METADATA := /source/isic_archive_snapshot/ISIC_metadata.parquet

check-milk10k: ## Fail unless MILK10K_DATA_DIR in .env names the main project's MILK10k folder (value never printed)
	@python3 tools/check_milk10k.py .env

check-sources-input: check-data ## Fail unless the snapshot metadata and every collection list are in DP_DATA_DIR
	@python3 ingest/fetch_collections.py --check

fetch-collections: check-data ## Download the image lists (metadata only) of the registry's ISIC collections into DP_DATA_DIR
	python3 ingest/fetch_collections.py

bronze-sources: check-sources-input reports-dir ## Adapters: bronze.source_images from the snapshot metadata and the lists
	$(SOURCES_RUN) /opt/dataplatform/jobs/bronze_sources.py --metadata $(SNAPSHOT_METADATA) --lists /source/isic_collections

silver-sources: check-milk10k reports-dir ## Silver: one row per image, taxonomy v2 (gate on unmapped labels), pairs, overlap
	$(SOURCES_RUN) /opt/dataplatform/jobs/silver_sources.py --milk10k-labels /milk10k/train_metadata.csv

gx-sources: reports-dir ## GX checkpoints of the taxonomy map and the multi-source silver tables (exit 0 / 1 / 2)
	$(SOURCES_RUN) /opt/dataplatform/quality/run_source_checks.py

source-image-stats: check-milk10k reports-dir ## Image statistics and dHash: sample objects in MinIO, MILK10k folder in place
	$(SOURCES_RUN) --master 'local[4]' /opt/dataplatform/jobs/source_image_stats.py --milk10k-root /milk10k

source-image-hashes: check-milk10k reports-dir ## sha256 and reduced-decode dHash per chunk (the dedup input), same images
	$(SOURCES_RUN) --master 'local[4]' /opt/dataplatform/jobs/source_image_hashes.py --milk10k-root /milk10k

source-dedup: reports-dir ## Dedup by isic_id, sha256 and dHash (banded), with the known-pair and shared-lesion checks
	$(SOURCES_RUN) /opt/dataplatform/jobs/source_dedup.py

gold-sources: reports-dir ## Gold source features, labels, pair features, and one data card per source (reports folder)
	$(SOURCES_RUN) /opt/dataplatform/jobs/gold_sources.py

feast-materialize-sources: ## Materialise the multi-source online view (lesion_pair_features) into Valkey
	$(FEAST_RUN) $(FEAST_JOBS)/materialize.py --views sources

data-cards-docs: ## Copy the data cards (Markdown, counts only) from the reports folder to docs/data-cards/
	@python3 tools/copy_data_cards.py .env docs/data-cards

demo-multi-source: ## Multi-source demo: adapters, taxonomy gate, GX, image statistics, dedup, gold, Feast, data cards in DP_REPORTS_DIR
	@$(MAKE) check-milk10k
	@$(MAKE) check-sources-input
	@docker image inspect $(JOB_IMAGE)-$(GIT_SHA) >/dev/null 2>&1 || $(MAKE) spark-image
	@docker image inspect $(FEAST_IMAGE)-$(FEAST_GIT_SHA) >/dev/null 2>&1 || $(MAKE) feast-image
	@$(MAKE) reports-dir
	@$(MAKE) up PROFILE=features
	@$(MAKE) feast-registry-setup
	@$(MAKE) bronze-sources
	@$(MAKE) silver-sources
	@$(MAKE) gx-sources
	@$(MAKE) source-image-stats
	@$(MAKE) source-image-hashes
	@$(MAKE) source-dedup
	@$(MAKE) gold-sources
	@$(MAKE) feast-apply
	@$(MAKE) feast-materialize-sources

stop-multi-source: ## Stop the multi-source demo
	@$(MAKE) down PROFILE=features
