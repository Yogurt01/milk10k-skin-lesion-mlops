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

.PHONY: help up down status config check-profile

help: ## List the targets
	@grep -E '^[a-zA-Z0-9_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'
	@echo "  PROFILE is one of: $(PROFILES)"

check-profile:
	@case " $(PROFILES) " in *" $(PROFILE) "*) ;; *) \
		echo "set PROFILE to one of: $(PROFILES) (got '$(PROFILE)')" >&2; exit 1;; esac

up: check-profile ## Start the services of PROFILE in the background
	$(COMPOSE) --profile $(PROFILE) up -d

down: check-profile ## Stop and remove the services of PROFILE (volumes are kept)
	$(COMPOSE) --profile $(PROFILE) down

status: ## Show the containers of the project (all profiles)
	$(COMPOSE) --profile '*' ps

config: ## Validate and print the Compose model; PROFILE is optional
	$(COMPOSE) $(if $(PROFILE),--profile $(PROFILE),) config
