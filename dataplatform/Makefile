# Phase 2 data platform tasks. Run from the repo root: make -C dataplatform up PROFILE=lake
# Run `make -C dataplatform help` for the list. One stage stack runs at a time (see README.md).
SHELL := /bin/bash
.DEFAULT_GOAL := help

PROJECT := milk10k-data
PROFILES := lake batch stream orchestration features
PROFILE ?=

# The env file is optional: without dataplatform/.env the defaults of compose.yaml apply.
ENV_FILE := $(if $(wildcard .env),--env-file .env,)
COMPOSE = docker compose -p $(PROJECT) -f compose/compose.yaml $(ENV_FILE)

# Variables that must be set (non-empty) in .env before a profile starts. Values are never printed.
REQUIRED_lake := MINIO_ROOT_USER MINIO_ROOT_PASSWORD LAKE_S3_ACCESS_KEY LAKE_S3_SECRET_KEY CATALOG_DB_USER CATALOG_DB_PASSWORD

SPARK_RUN = $(COMPOSE) run --rm --no-deps spark /opt/spark/bin/spark-submit
TRINO_EXEC = $(COMPOSE) exec -T trino trino --catalog lake

.PHONY: help up down status config check-profile check-env spark-image catalog-check trino-shell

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

spark-image: ## Build the Spark job image (pinned base digest and jar checksums)
	$(COMPOSE) --profile lake-jobs build spark

catalog-check: ## Prove Spark and Trino share the Iceberg catalog (lake profile must be up)
	$(SPARK_RUN) /opt/dataplatform/jobs/catalog_check.py create
	$(TRINO_EXEC) --file /opt/checks/catalog_check.sql
	$(SPARK_RUN) /opt/dataplatform/jobs/catalog_check.py list

trino-shell: ## Open the Trino CLI on catalog lake (lake profile must be up)
	$(COMPOSE) exec trino trino --catalog lake
