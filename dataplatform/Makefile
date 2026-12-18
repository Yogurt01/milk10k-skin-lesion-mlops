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
CLINIC_ACCOUNTS := CLINIC_DB_USER CLINIC_DB_PASSWORD CLINIC_READER_USER CLINIC_READER_PASSWORD CLINIC_CDC_USER CLINIC_CDC_PASSWORD
REQUIRED_batch := $(REQUIRED_lake) $(CLINIC_ACCOUNTS) DP_REPORTS_DIR
REQUIRED_stream := $(CLINIC_ACCOUNTS) DP_DATA_DIR DP_REPORTS_DIR

# Package folder under DP_DATA_DIR to ingest (its dataset_id; must have a row in ingest/dataset_releases.csv).
DATASET ?= isic2018_task3_train

SPARK_RUN = $(COMPOSE) run --rm --no-deps spark /opt/spark/bin/spark-submit
# Phase 2 Python environment (uv project in this folder; never phase 1's serving/.venv).
UV_EXPORT = uv export --project . --frozen --no-dev --no-group spark --group test --no-emit-project --no-header -q
# Flink image environment: separate uv project (PyFlink pins pyarrow<21, pandas<2.3); runtime packages only.
FLINK_UV_EXPORT = uv export --project flink --frozen --no-dev --no-emit-project --no-header -q
FLINK_UV_EXPORT_TEST = uv export --project flink --frozen --only-group test --no-emit-project --no-header -q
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
	$(FLINK_UV_EXPORT_TEST) -o flink/requirements-test.txt

check-lock: ## Fail when a lock is stale or an image requirements file differs from its lock
	uv lock --project . --check
	@$(UV_EXPORT) | diff -q - spark/requirements.txt >/dev/null \
		|| { echo "spark/requirements.txt differs from uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	uv lock --project flink --check
	@$(FLINK_UV_EXPORT) | diff -q - flink/requirements.txt >/dev/null \
		|| { echo "flink/requirements.txt differs from flink/uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@$(FLINK_UV_EXPORT_TEST) | diff -q - flink/requirements-test.txt >/dev/null \
		|| { echo "flink/requirements-test.txt differs from flink/uv.lock: run make -C dataplatform lock" >&2; exit 1; }
	@echo "uv.lock, flink/uv.lock and the three requirements files are in sync"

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
stream-stats: ## Sample docker stats of the project every 5 s for DURATION seconds; max per service and total
	@python3 tools/sample_stats.py --project $(PROJECT) --seconds $(DURATION)
