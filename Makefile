SCAFFOLD_ROOT := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))
include $(SCAFFOLD_ROOT).scaffold-profile
SHELL := /bin/bash
PROJECT_NAME ?= $(notdir $(CURDIR))
DIFF_BASE ?= origin/main
DEV_COMPOSE_PROJECT ?= $(PROJECT_NAME)-dev
PROD_COMPOSE_PROJECT ?= $(PROJECT_NAME)-prod
EPHEMERAL_COMPOSE_PROJECT ?= $(PROJECT_NAME)-ephemeral
RELEASE_IMAGE_PREFIX ?= local/$(PROJECT_NAME)
RELEASE_REVISION ?= $(shell git rev-parse HEAD)
RELEASE_BACKEND_TAG ?= $(RELEASE_IMAGE_PREFIX)-backend:$(RELEASE_REVISION)
RELEASE_WEB_TAG ?= $(RELEASE_IMAGE_PREFIX)-web:$(RELEASE_REVISION)
RELEASE_BACKUP_TAG ?= $(RELEASE_IMAGE_PREFIX)-backup:$(RELEASE_REVISION)
RELEASE_FILE ?= deploy/releases/$(RELEASE_REVISION).env
RELEASE_PLATFORM ?=
PROD_HTTPS_PORT ?= 18443
export PROD_HTTPS_PORT
UV_IMAGE ?= ghcr.io/astral-sh/uv:0.8.17-python3.12-bookworm-slim@sha256:c6fad5e08092142ea53fc03cbebb6304c5d06a25dd53ab450114f6c5f03376a7
SCAFFOLD_BACKUP_PROFILE ?= immutable-backup
CI_BACKUP_PROFILES ?= immutable-backup
DEV_ENV_FILE ?= deploy/.env.dev
-include $(DEV_ENV_FILE)
# Save the dev URL before loading production settings.
DEV_DATABASE_URL := $(DATABASE_URL)
DEV_COMPOSE_FILES = -f $(DEV_COMPOSE_FILE)
PROD_ENV_FILE ?= deploy/.env.prod
-include $(PROD_ENV_FILE)
DEPLOYMENT_STATE_DIR ?= $(or $(XDG_STATE_HOME),$(HOME)/.local/state)/dev-scaffold
COMPOSE_PROD_BASE = COMPOSE_PROJECT_NAME=$(PROD_COMPOSE_PROJECT) \
	$(if $(HOST_INGRESS_PORT),HOST_INGRESS_PORT="$(HOST_INGRESS_PORT)") \
	PROD_ENV_FILE=$(abspath $(PROD_ENV_FILE)) docker compose --project-directory $(COMPOSE_PROJECT_DIR) \
	$(PROD_COMPOSE_FILES) $(PROD_COMPOSE_PROFILES) --env-file $(PROD_ENV_FILE)
COMPOSE_PROD = $(COMPOSE_PROD_BASE) --env-file $(RELEASE_FILE)
COMPOSE_MONITOR = MONITOR_SECRETS_DIR="$(abspath deploy/secrets)" $(COMPOSE_PROD) \
	-f $(if $(MONITORING_COMPOSE_FILE),$(MONITORING_COMPOSE_FILE),deploy/docker-compose.external-monitoring.yml) --profile monitoring
COMPOSE_EPHEMERAL_BASE = COMPOSE_PROJECT_NAME=$(EPHEMERAL_COMPOSE_PROJECT) \
	PROD_ENV_FILE=$(abspath $(EPHEMERAL_ENV_FILE)) HOST_INGRESS_PORT=$(EPHEMERAL_HTTP_PORT) \
	PROD_HTTPS_PORT=$(EPHEMERAL_HTTPS_PORT) INGRESS_CERTS_PATH="$(EPHEMERAL_CERTS_PATH)" \
	docker compose --project-directory $(COMPOSE_PROJECT_DIR) $(EPHEMERAL_COMPOSE_FILES) \
	--env-file $(EPHEMERAL_ENV_FILE)
COMPOSE_EPHEMERAL = $(COMPOSE_EPHEMERAL_BASE) --env-file $(RELEASE_FILE)
RELEASE_PULL ?= $(COMPOSE) pull $(APPLICATION_SERVICE) $(PROD_WEB_SERVICE)$(if $(BACKUP_BUILD_COMMAND), backup)
RUN_RELEASE = $(COMPOSE) run --rm --no-deps$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS)) $(APPLICATION_SERVICE)
MIGRATE_RELEASE = $(RUN_RELEASE) python -m app.manage migrate
# Resolve production configuration before a release manifest or its images exist.
RELEASE_CONFIG_IMAGES = RELEASE_BACKEND_IMAGE=$(RELEASE_BACKEND_TAG) RELEASE_WEB_IMAGE=$(RELEASE_WEB_TAG) \
	RELEASE_IMAGE_PREFIX=$(RELEASE_IMAGE_PREFIX) RELEASE_REVISION=$(RELEASE_REVISION) \
	$(if $(RELEASE_BACKUP_IMAGE),RELEASE_BACKUP_IMAGE="$(RELEASE_BACKUP_IMAGE)")
COMPOSE_PROD_WITHOUT_MANIFEST = $(RELEASE_CONFIG_IMAGES) $(COMPOSE_PROD_BASE)
HOST_INGRESS ?= 1
LOCAL_TLS ?= 0
# Capture tenant/operator input before the smoke-test placeholder default.
PREPARE_PUBLIC_HOST := $(HOST_INGRESS_HOST)
HOST_INGRESS_HOST ?= 127.0.0.1
APP_HOST ?= 127.0.0.1
DEV_HTTP_PORT ?= 8080
export DEV_HTTP_PORT
DEV_URL_ROOT ?= http://127.0.0.1:$(DEV_HTTP_PORT)
CURL_FLAGS ?= -H 'Host: $(APP_HOST)'
ifdef RELEASE_HTTP_PORT
HOST_INGRESS_PORT ?= $(RELEASE_HTTP_PORT)
endif
ifeq ($(HOST_INGRESS),1)
PROD_HTTPS_URL ?= https://$(HOST_INGRESS_HOST)
else
PROD_HTTPS_URL ?= https://127.0.0.1:$(PROD_HTTPS_PORT)
PROD_HTTPS_CA ?= deploy/nginx/certs/server.crt
endif
PROD_HTTPS_CURL_FLAGS = --proto '=https' --proto-redir '=https' -L $(if $(PROD_HTTPS_CA),--cacert '$(PROD_HTTPS_CA)')

.PHONY: profiles
profiles:
	@python3 scripts/profile_metadata.py --application '$(SCAFFOLD_PROFILE)' \
		--backup '$(SCAFFOLD_BACKUP_PROFILE)' --applications $(CI_PROFILES) \
		--backups $(CI_BACKUP_PROFILES)

EPHEMERAL_ENV_FILE ?= $(CURDIR)/.tmp/ephemeral.env
EPHEMERAL_HTTP_PORT ?= 18082
EPHEMERAL_HTTPS_PORT ?= 18445
UV_RUN = uv run --project $(CONTAINER_PYTHON_PROJECT_DIR)
PRECOMMIT_CONFIG := .pre-commit-config.yaml
GIT_COMMON_DIR ?= $(shell git rev-parse --path-format=absolute --git-common-dir)
HOST_UID ?= $(shell id -u)
HOST_GID ?= $(shell id -g)
COMPOSE_DEV = COMPOSE_PROJECT_NAME=$(DEV_COMPOSE_PROJECT) APP_HOST=$(APP_HOST) DEV_HTTP_PORT=$(DEV_HTTP_PORT) \
	GIT_COMMON_DIR="$(GIT_COMMON_DIR)" HOST_UID=$(HOST_UID) HOST_GID=$(HOST_GID) \
	docker compose --project-directory $(COMPOSE_PROJECT_DIR) \
	$(DEV_COMPOSE_FILES)$(if $(DEV_COMPOSE_PROFILES), $(DEV_COMPOSE_PROFILES))$(if $(wildcard $(DEV_ENV_FILE)), --env-file "$(DEV_ENV_FILE)")
DEV_RUN_BACKEND_MAKE = $(COMPOSE_DEV) run --rm --workdir /workspace/backend --env REPO_DIR=/workspace $(1) \
	$(APPLICATION_SERVICE) make --no-print-directory -f /workspace/Makefile SCAFFOLD_PROFILE=$(SCAFFOLD_PROFILE)
DJANGO_DEV_MANAGE = $(COMPOSE_DEV) run --rm$(if $(1), $(1)) --workdir $(CONTAINER_PYTHON_PROJECT_DIR) \
	$(APPLICATION_SERVICE) $(UV_RUN) python -m app.manage

include $(SCAFFOLD_ROOT)profiles/$(SCAFFOLD_PROFILE)/profile.mk

.DEFAULT_GOAL := help
.PHONY: setup setup-backend
setup: setup-backend ## Prepare Docker development dependencies from committed lockfiles
setup-backend:
	$(COMPOSE_DEV) build $(APPLICATION_SERVICE)

.PHONY: build
RELEASE_RUNTIME_FILES = $(sort $(filter-out -f,$(PROD_COMPOSE_FILES) $(EPHEMERAL_COMPOSE_FILES)) $(STANDALONE_COMPOSE_FILE))
build: ## Build and record production images and prepare pinned runtime dependencies
	@set -e -o pipefail; \
		head="$$(git rev-parse --verify HEAD)"; \
		changes="$$(git status --porcelain=v1 --untracked-files=all)"; \
		test -z "$$changes" || { echo 'Commit changes before building a release.' >&2; exit 1; }; \
		test "$$head" = '$(RELEASE_REVISION)' || { echo 'RELEASE_REVISION must match HEAD.' >&2; exit 1; }; \
		context="$$(mktemp -d)"; trap 'rm -rf -- "$$context"' EXIT; \
		git archive "$$head" | tar -xf - -C "$$context"; \
		docker build -f "$$context/$(RELEASE_BACKEND_DOCKERFILE)" --target prod \
			-t $(RELEASE_BACKEND_TAG) $(if $(RELEASE_PLATFORM),--platform $(RELEASE_PLATFORM)) \
			--label org.opencontainers.image.revision="$$head" "$$context/$(RELEASE_BACKEND_CONTEXT)"; \
		docker build -f "$$context/$(RELEASE_WEB_DOCKERFILE)" \
			-t $(RELEASE_WEB_TAG) $(if $(RELEASE_PLATFORM),--platform $(RELEASE_PLATFORM)) \
			--label org.opencontainers.image.revision="$$head" "$$context"; \
		$(if $(BACKUP_BUILD_COMMAND),$(call BACKUP_BUILD_COMMAND,"$$context",$$head);) \
		python3 scripts/pull_runtime_images.py "$$context" \
			$(if $(RELEASE_PLATFORM),--platform "$(RELEASE_PLATFORM)") $(RELEASE_RUNTIME_FILES); \
		python3 scripts/record_local_release.py --revision "$$head" \
			--profile $(SCAFFOLD_PROFILE) --prefix $(RELEASE_IMAGE_PREFIX) \
			--backend $(RELEASE_BACKEND_TAG) --web $(RELEASE_WEB_TAG) \
			$(if $(BACKUP_BUILD_COMMAND),--backup "$(RELEASE_BACKUP_IMAGE)") \
			$(if $(RELEASE_BACKEND_USER),--backend-user $(RELEASE_BACKEND_USER)) \
			$(if $(RELEASE_WEB_USER),--web-user $(RELEASE_WEB_USER)) \
			$(if $(RELEASE_PLATFORM),--platform $(RELEASE_PLATFORM)) --output $(RELEASE_FILE)

.PHONY: download download-latest
download: ## Obtain the recorded release for the exact revision without changing the checkout
	@python3 "$(SCAFFOLD_ROOT)scripts/download_release.py" "$(RELEASE_REVISION)" "$(SCAFFOLD_PROFILE)" \
		"$(RELEASE_FILE)" --state "$(DEPLOYMENT_STATE_DIR)" --project "$(PROJECT_NAME)" \
		--compose-project "$(PROD_COMPOSE_PROJECT)" $(if $(BACKUP_BUILD_COMMAND),--backup) $(RELEASE_RUNTIME_FILES)

download-latest: ## Check out the newest successful main release and download its recorded images
	@python3 "$(SCAFFOLD_ROOT)scripts/download_release.py" --latest "$(MAKE_COMMAND)"

.PHONY: image-check
image-check: ## Validate recorded application images and report installed versions
	@python3 "$(SCAFFOLD_ROOT)scripts/check_release_images.py" --manifest "$(RELEASE_FILE)" \
		--profile "$(SCAFFOLD_PROFILE)" $(if $(RELEASE_PLATFORM),--platform "$(RELEASE_PLATFORM)") \
		$(if $(BACKUP_BUILD_COMMAND),--require-backup) \
		$(if $(RELEASE_BACKEND_USER),--backend-user "$(RELEASE_BACKEND_USER)") \
		$(if $(RELEASE_WEB_USER),--web-user "$(RELEASE_WEB_USER)")

.PHONY: ci-ephemeral
ci-ephemeral: ## Check source and exercise the recorded release in disposable Compose
	$(MAKE) setup
	$(MAKE) check
	$(MAKE) build
	$(MAKE) image-check
	@trap 'status=$$?; $(MAKE) rm-ephemeral HOST_INGRESS=0 || { if [ "$$status" -eq 0 ]; then exit 1; fi; }; exit "$$status"' EXIT; \
		$(MAKE) up-ephemeral HOST_INGRESS=0 && \
		$(MAKE) integration-test-ephemeral HOST_INGRESS=0 && \
		$(MAKE) verify-ephemeral HOST_INGRESS=0 && \
		$(MAKE) down-ephemeral HOST_INGRESS=0 && \
		$(MAKE) up-ephemeral HOST_INGRESS=1 && \
		$(MAKE) verify-ephemeral HOST_INGRESS=1

.PHONY: publish
publish: ## Push verified images and record their immutable digests
	docker push $(RELEASE_BACKEND_TAG)
	docker push $(RELEASE_WEB_TAG)
	$(if $(BACKUP_BUILD_COMMAND),docker push $(RELEASE_BACKUP_TAG))
	@mkdir -p $(dir $(RELEASE_FILE))
	@set -e -o pipefail; \
	published_digest() { \
		local tag="$$1" repository="$${1%:*}" digest; \
		digest="$$(docker image inspect --format='{{range .RepoDigests}}{{println .}}{{end}}' "$$tag" | \
			awk -F@ -v repository="$$repository" '$$1 == repository {print $$2}')"; \
		if ! [[ "$$digest" =~ ^sha256:[0-9a-f]{64}$$ ]]; then \
			echo "Expected one published digest for $$repository" >&2; return 1; \
		fi; \
		printf '%s@%s' "$$repository" "$$digest"; \
	}; \
	backend="$$(published_digest "$(RELEASE_BACKEND_TAG)")"; \
	web="$$(published_digest "$(RELEASE_WEB_TAG)")"; \
	$(if $(BACKUP_BUILD_COMMAND),backup="$$(published_digest "$(RELEASE_BACKUP_TAG)")";) \
	{ printf 'SCAFFOLD_PROFILE=%s\nRELEASE_REVISION=%s\nRELEASE_IMAGE_PREFIX=%s\nRELEASE_BACKEND_IMAGE=%s\nRELEASE_WEB_IMAGE=%s\n' \
		'$(SCAFFOLD_PROFILE)' '$(RELEASE_REVISION)' '$(RELEASE_IMAGE_PREFIX)' "$$backend" "$$web"; \
		$(if $(BACKUP_BUILD_COMMAND),printf 'RELEASE_BACKUP_IMAGE=%s\n' "$$backup";) \
	} > $(RELEASE_FILE); \
	echo "Recorded $(RELEASE_FILE)"

.PHONY: precommit precommit-backend
precommit: precommit-backend ## Run repository pre-commit hooks in the Docker toolchain
precommit-backend:
	$(COMPOSE_DEV) run --rm --no-deps --workdir /workspace \
		--user "$(HOST_UID):$(HOST_GID)" --env HOME=/tmp \
		--env SKIP="$${SKIP:+$$SKIP,}fe-eslint,fe-prettier" \
		--volume "$(GIT_COMMON_DIR):$(GIT_COMMON_DIR):ro" \
		$(APPLICATION_SERVICE) $(UV_RUN) --no-sync pre-commit run \
		--config "$(PRECOMMIT_CONFIG)" --all-files

.PHONY: hooks preflight clean
hooks: ## Install the pre-commit check for this Git worktree
	python3 "$(SCAFFOLD_ROOT)scripts/install_worktree_hooks.py"

preflight: format lint typecheck coverage precommit ## Format, lint, typecheck, check coverage, and run pre-commit
	@echo "✅ Preflight complete."

clean: ## Remove regenerable tool caches
	find . -name "__pycache__" -type d -prune -exec rm -rf {} +
	find . -name "*.pyc" -delete
	rm -rf backend/.pytest_cache backend/.mypy_cache

.PHONY: initialize-release
initialize-release: COMPOSE =
initialize-release: ## Initialize the database and static volume with the recorded backend image
	$(if $(strip $(COMPOSE)),,@echo 'Set COMPOSE to the intended release Compose command' >&2; exit 1)
	@test -f "$(RELEASE_FILE)" || { echo 'Set RELEASE_FILE to a recorded release manifest'; exit 1; }
	$(COMPOSE) config --quiet
	$(RELEASE_PULL)
	$(COMPOSE) up -d --no-build$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS)) db
	$(RUN_RELEASE) python -m app.manage check --deploy
	$(MIGRATE_RELEASE)
	$(RUN_RELEASE) python -m app.manage collectstatic --noinput --clear

.PHONY: deploy-release rollback-release
deploy-release: initialize-release ## Deploy the recorded images through normal production initialization
	$(COMPOSE) up -d --no-build$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS))

rollback-release: deploy-release ## Deploy a previously recorded release manifest

.PHONY: rollback-prod
rollback-prod: ## Restore the previous production release and snapshot; requires CONFIRM=rollback-prod
	@python3 "$(SCAFFOLD_ROOT)scripts/rollback_prod.py" "$(DEPLOYMENT_STATE_DIR)" "$(PROJECT_NAME)" \
		"$(PROD_COMPOSE_PROJECT)" "$(MAKE_COMMAND)" --confirm "$(CONFIRM)" \
		$(if $(filter command environment,$(origin RELEASE_REVISION)),--revision "$(RELEASE_REVISION)") \
		$(if $(filter command environment,$(origin BACKUP_SNAPSHOT)),--snapshot "$(BACKUP_SNAPSHOT)")

.PHONY: shell-dev shell-prod migrate-prod monitor-check-prod monitor-check-external-prod logs-prod-monitor
shell-dev: ## Shell into the development application container
	$(COMPOSE_DEV) exec $(APPLICATION_SERVICE) bash

shell-prod: ## Shell into the production application container
	$(COMPOSE_PROD) exec $(APPLICATION_SERVICE) bash

migrate-prod: prepare-prod ## Back up production and apply migrations without starting the application
	$(if $(filter immutable-backup,$(SCAFFOLD_BACKUP_PROFILE)),,@echo 'migrate-prod requires the production backup profile.' >&2; exit 1)
	@$(call RUN_PROD_RELEASE,.migrate-release,--migration-only --backup)

.PHONY: .migrate-release
.migrate-release: COMPOSE =
.migrate-release:
	$(if $(strip $(COMPOSE)),,@echo 'Set COMPOSE to the intended release Compose command' >&2; exit 1)
	$(MIGRATE_RELEASE)

monitor-check-prod: ## Run operational checks once and report their state
	$(COMPOSE_PROD) run --rm $(APPLICATION_SERVICE) python -m app.manage monitor_operational_integrity

monitor-check-external-prod: ## Run checks once through the external monitoring profile
	$(COMPOSE_MONITOR) run --rm monitor python -m app.manage monitor_operational_integrity

logs-prod-monitor: ## Follow the unattended production monitor
	$(COMPOSE_PROD) --profile monitoring logs -f monitor

.PHONY: coverage coverage-backend coverage-in-container
# Source checks use Django's fallback settings without the Compose dev database.
SOURCE_CHECK_ARGS := --no-deps --env DATABASE_URL=
coverage: coverage-backend ## Run tests and enforce coverage in Docker
coverage-backend:
	$(call DEV_RUN_BACKEND_MAKE,$(SOURCE_CHECK_ARGS)) \
		DIFF_BASE="$(DIFF_BASE)" coverage-in-container

coverage-in-container:
	cd "$(SCAFFOLD_ROOT)backend" && $(UV_RUN) pytest -c "$(SCAFFOLD_ROOT)$(PYTHON_PROJECT_DIR)/pyproject.toml" \
		--cov=src --cov-config=pyproject.toml --cov-report=term-missing --cov-report=xml
	cd "$(SCAFFOLD_ROOT)backend" && $(UV_RUN) diff-cover coverage.xml --config-file pyproject.toml \
		$(if $(DIFF_BASE),--compare-branch=$(DIFF_BASE))

.PHONY: check django-check
check: ## Run source quality gates through the development toolchain
	+@python3 "$(SCAFFOLD_ROOT)scripts/record_source_check.py" "$(SCAFFOLD_PROFILE)" "$(DIFF_BASE)" "$(MAKE)" \
		format-check lint typecheck coverage migrations-check django-check

django-check: ## Run Django's production deployment checks
	$(COMPOSE_DEV) run --rm --no-deps \
		--env DJANGO_SETTINGS_MODULE=app.project.settings.prod \
		--env DJANGO_SECRET_KEY=check-only-abcdefghijklmnopqrstuvwxyz-0123456789-ABCDEFGHIJKLMNOPQRSTUVWXYZ \
		--env DATABASE_URL=postgresql://app:app@db:5432/app \
		$(APPLICATION_SERVICE) $(UV_RUN) python -m app.manage check --deploy

.PHONY: lint lint-backend lint-backend-in-container
lint: lint-backend ## Run lint checks in Docker
lint-backend:
	$(call DEV_RUN_BACKEND_MAKE,--no-deps) lint-backend-in-container

lint-backend-in-container:
	$(UV_RUN) python /workspace/backend/scripts/check_no_any.py
	$(UV_RUN) ruff check --config /workspace/backend/pyproject.toml .

.PHONY: typecheck typecheck-backend typecheck-backend-in-container
typecheck: typecheck-backend ## Run type checks in Docker
typecheck-backend:
	$(call DEV_RUN_BACKEND_MAKE,--no-deps) typecheck-backend-in-container

typecheck-backend-in-container:
	$(UV_RUN) mypy --config-file /workspace/backend/pyproject.toml .

.PHONY: test test-in-container test-backend test-backend-in-container
test: test-backend ## Run tests in Docker
test-backend:
	$(call DEV_RUN_BACKEND_MAKE,--env PYTEST_ADDOPTS) test-backend-in-container

test-in-container: test-backend-in-container
test-backend-in-container:
	cd "$(SCAFFOLD_ROOT)backend" && $(UV_RUN) pytest -q -c "$(SCAFFOLD_ROOT)$(PYTHON_PROJECT_DIR)/pyproject.toml"

.PHONY: format format-check format-check-backend
RUFF = $(COMPOSE_DEV) run --rm --no-deps --workdir /workspace/backend $(APPLICATION_SERVICE) $(UV_RUN) ruff
format: ## Apply Python lint fixes and formatting in Docker
	$(RUFF) check --config /workspace/backend/pyproject.toml --fix .
	$(RUFF) format --config /workspace/backend/pyproject.toml .

format-check: format-check-backend ## Check formatting in Docker without source fixes
format-check-backend:
	$(RUFF) format --config /workspace/backend/pyproject.toml --check .

.PHONY: help help-verbose
help: ## List available commands
	@grep -hE '^[a-zA-Z0-9_.-]+:.*?## ' $(MAKEFILE_LIST) \
		| sort -u | awk 'BEGIN {FS=":.*?## "} \
		{printf "  \033[36m%-24s\033[0m %s\n", $$1, $$2}'

help-verbose: help ## Alias for help

.PHONY: deps-lock
deps-lock: ## Refresh the selected package locks and image digest pins
	python3 scripts/lock_dependencies.py --python-project $(PYTHON_PROJECT_DIR) \
		$(if $(FRONTEND_DIR),--frontend $(FRONTEND_DIR)) Makefile $(DEPENDENCY_IMAGE_FILES)

COMPOSE ?= $(COMPOSE_DEV)
URL_ROOT ?= $(DEV_URL_ROOT)
CURL_CMD = curl $(CURL_FLAGS) -fsS
ENV ?= dev
down-dev logs-dev ps-dev wait-dev: COMPOSE = $(COMPOSE_DEV)
down-prod: COMPOSE = $(COMPOSE_PROD_WITHOUT_MANIFEST)
logs-prod ps-prod wait-prod verify-prod: COMPOSE = $(COMPOSE_PROD)
wait-prod verify-prod: URL_ROOT = $(PROD_HTTPS_URL)
wait-prod verify-prod: CURL_CMD = curl $(PROD_HTTPS_CURL_FLAGS) -fsS
down-ephemeral: COMPOSE = $(RELEASE_CONFIG_IMAGES) $(COMPOSE_EPHEMERAL_BASE)
logs-ephemeral ps-ephemeral: COMPOSE = $(COMPOSE_EPHEMERAL)

.PHONY: down logs ps wait restart restart-dev restart-prod ps-prod ps-ephemeral wait-dev wait-prod
down down-dev down-prod down-ephemeral:
	$(COMPOSE) down --remove-orphans

logs logs-dev logs-prod logs-ephemeral:
	$(COMPOSE) logs -f --tail=200

ps ps-dev ps-prod ps-ephemeral:
	$(COMPOSE) ps

wait:
	@echo "Waiting for backend on $(URL_ROOT)/api/healthz ..."
	@for i in $$(seq 1 60); do \
		if $(CURL_CMD) "$(URL_ROOT)/api/healthz" >/dev/null; then \
			echo "Backend is up"; exit 0; \
		fi; \
		sleep 1; \
	done; \
	echo "Backend did not become ready in time"; \
	$(COMPOSE) logs || true; \
	exit 1

wait-dev: wait ## Wait for development health
wait-prod: wait ## Wait for production health

.PHONY: .verify-http verify-dev verify-prod
verify-dev: .verify-http ## Check development health, static delivery, and homepage
verify-prod: .verify-http ## Check production health, static delivery, and homepage over HTTPS
.verify-http: wait
	$(CURL_CMD) "$(URL_ROOT)/api/healthz" >/dev/null
	$(CURL_CMD) "$(URL_ROOT)/static/smoketest.txt" >/dev/null
	$(CURL_CMD) "$(URL_ROOT)/" | grep -qi '$(SMOKE_HOME_PATTERN)'

restart-dev: ENV := dev
restart-prod: ENV := prod
restart-dev: ## Restart development services
restart-prod: .check-prod-restart ## Restart production services
restart restart-dev restart-prod:
	$(MAKE) down-$(ENV)
	$(MAKE) up-$(ENV)

.PHONY: .check-prod-restart
.check-prod-restart:
	@$(CHECK_PROD_TLS)
	@$(PROD_RELEASE_HISTORY) $(PROD_PROMOTION_FLAGS)

.PHONY: up-dev down-dev logs-dev ps-dev up-prod down-prod logs-prod
up-dev: ## Build and start development services
	@$(DEV_RUNTIME_IMAGES)
	$(COMPOSE_DEV) up -d --build

down-dev: ## Stop development services and orphans while preserving volumes

logs-dev: ## Follow recent development logs

ps-dev: ## List development containers
ps-prod: ## List production containers
ps-ephemeral: ## List ephemeral containers

down-prod: ## Stop production services while preserving volumes

.PHONY: rm-dev rm-prod rm-ephemeral check-project
rm-dev: CHECKED_ENV = DEV
rm-dev: COMPOSE = $(COMPOSE_DEV)
rm-dev: RM_PRECHECK = test "$(CONFIRM)" = rm-dev || { echo 'Run make rm-dev CONFIRM=rm-dev to remove development data, local configuration, and dependency caches.' >&2; exit 1; };
rm-dev: RM_CHECKOUT_STATE = rm -f -- $(if $(filter $(abspath deploy/.env.dev),$(abspath $(DEV_ENV_FILE))),deploy/.env.dev) \
	backend/src/app/db.sqlite3 backend/src/app/db.sqlite3-journal backend/src/app/db.sqlite3-wal backend/src/app/db.sqlite3-shm && \
	if [ ! -L .local ]; then rm -rf -- .local/backups-dev .local/backups-dev.password .local/recovery-dev.env; fi
rm-dev: ## Remove development data, backups, local configuration, and dependency caches; requires CONFIRM=rm-dev

rm-prod rm-ephemeral: RM_STATE_WRAPPER = python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" "$(DEPLOYMENT_STATE_DIR)" "$(PROJECT_NAME)" --environment "$(@:rm-%=%)" --remove env
rm-prod: CHECKED_ENV = PROD
rm-prod: COMPOSE = $(COMPOSE_PROD_WITHOUT_MANIFEST)
rm-prod: RM_PRECHECK = test "$(CONFIRM)" = rm-prod || { echo 'Run make rm-prod CONFIRM=rm-prod to remove production containers, volumes, and local release records.' >&2; exit 1; };
rm-prod: ## Remove production volumes and local release records; requires CONFIRM=rm-prod

rm-ephemeral: CHECKED_ENV = EPHEMERAL
rm-ephemeral: COMPOSE = $(RELEASE_CONFIG_IMAGES) $(COMPOSE_EPHEMERAL_BASE)
rm-ephemeral: RM_PRECHECK = test -f "$(EPHEMERAL_ENV_FILE)" || exit 0;
rm-ephemeral: ## Remove ephemeral services and disposable test volumes

CHECKED_PROJECT = $($(CHECKED_ENV)_COMPOSE_PROJECT)
OTHER_ENVIRONMENTS = $(filter-out $(CHECKED_ENV),PROD DEV EPHEMERAL)
OTHER_PROJECTS = $(foreach environment,$(OTHER_ENVIRONMENTS),$($(environment)_COMPOSE_PROJECT))

check-project:
	@test -n "$(CHECKED_PROJECT)" || { echo 'Select a Compose project to check.' >&2; exit 1; }
	@$(if $(filter $(CHECKED_PROJECT),$(OTHER_PROJECTS)),echo 'The Compose project must be distinct from both $(firstword $(OTHER_ENVIRONMENTS)) and $(lastword $(OTHER_ENVIRONMENTS)).' | tr '[:upper:]' '[:lower:]' >&2; exit 1,true)

rm-dev rm-prod rm-ephemeral:
	@$(MAKE) check-project CHECKED_ENV="$(CHECKED_ENV)"
	@$(RM_PRECHECK) $(RM_STATE_WRAPPER) $(COMPOSE) --profile '*' down -v --remove-orphans
	@$(RM_DEPENDENCY_CACHE)
	@$(RM_CHECKOUT_STATE)

logs-prod: ## Follow recent production logs

.PHONY: initialize-ephemeral up-ephemeral down-ephemeral logs-ephemeral
EPHEMERAL_PROJECT_TARGETS := down-ephemeral verify-ephemeral integration-test-ephemeral prepare-ephemeral
$(EPHEMERAL_PROJECT_TARGETS): CHECKED_ENV = EPHEMERAL
$(EPHEMERAL_PROJECT_TARGETS): check-project
EPHEMERAL_CERTS_PATH := $(dir $(abspath $(EPHEMERAL_ENV_FILE)))certs
EPHEMERAL_HTTPS_URL = https://127.0.0.1:$(EPHEMERAL_HTTPS_PORT)
EPHEMERAL_CURL = curl -fsS --cacert "$(EPHEMERAL_CERTS_PATH)/server.crt" -H 'Host: $(HOST_INGRESS_HOST)'
RECORD_EPHEMERAL_CHECK = containers="$$( $(COMPOSE_EPHEMERAL) ps -q $(APPLICATION_SERVICE) $(PROD_WEB_SERVICE) )" && \
	python3 "$(SCAFFOLD_ROOT)scripts/record_runtime_check.py" "$(RELEASE_FILE)" "$(SCAFFOLD_PROFILE)" \
		"$(EPHEMERAL_COMPOSE_PROJECT)" "$(HOST_INGRESS)" "$(APPLICATION_SERVICE)" "$(PROD_WEB_SERVICE)" "$(1)" "$$containers"

.PHONY: verify-ephemeral
verify-ephemeral integration-test-ephemeral: COMPOSE = $(COMPOSE_EPHEMERAL)
verify-ephemeral integration-test-ephemeral: URL_ROOT = $(EPHEMERAL_URL_ROOT)
verify-ephemeral integration-test-ephemeral: CURL_CMD = $(EPHEMERAL_CURL_CMD)
verify-ephemeral: .verify-http ## Verify the running ephemeral release in its selected ingress mode

ifeq ($(HOST_INGRESS),1)
EPHEMERAL_URL_ROOT = http://127.0.0.1:$(EPHEMERAL_HTTP_PORT)
EPHEMERAL_CURL_CMD = curl -fsS -H 'Host: $(HOST_INGRESS_HOST)' -H 'X-Forwarded-Proto: https'
verify-ephemeral:
	@set -o pipefail; $(COMPOSE_EPHEMERAL) config --format json | \
		HOST_INGRESS_HOST="$(HOST_INGRESS_HOST)" python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --host-ingress $(APPLICATION_SERVICE)
	@location="$$(curl -fsS -D - -o /dev/null \
		-H 'Host: $(HOST_INGRESS_HOST)' -H 'X-Forwarded-Proto: https' \
		'$(URL_ROOT)/admin' \
		| awk 'tolower($$1) == "location:" {sub(/\r$$/, "", $$2); print $$2}')"; \
	test "$$location" = '/admin/' || { \
		echo "Django admin slash redirect was not routed (got $$location)"; \
		exit 1; \
	}
	@location="$$(curl -fsS -D - -o /dev/null \
		-H 'Host: $(HOST_INGRESS_HOST)' -H 'X-Forwarded-Proto: https' \
		'$(URL_ROOT)/admin/' \
		| awk 'tolower($$1) == "location:" {sub(/\r$$/, "", $$2); print $$2}')"; \
	case "$$location" in \
		/admin/login/*) ;; \
		*) echo "Django admin login was not routed (got $$location)"; exit 1 ;; \
	esac
	@code="$$(curl -sS -o /dev/null -w '%{http_code}' \
		-H 'Host: $(HOST_INGRESS_HOST)' \
		'$(URL_ROOT)/api/healthz')"; \
	test "$$code" = "301" || { \
		echo "Origin must require the trusted ingress scheme header (got $$code)"; \
		exit 1; \
	}
else
EPHEMERAL_URL_ROOT = $(EPHEMERAL_HTTPS_URL)
EPHEMERAL_CURL_CMD = $(EPHEMERAL_CURL)
verify-ephemeral:
	@curl -fsSI -H 'Host: $(HOST_INGRESS_HOST)' \
		'http://127.0.0.1:$(EPHEMERAL_HTTP_PORT)/' \
		| grep -Eiq '^location: https://$(HOST_INGRESS_HOST):$(EPHEMERAL_HTTPS_PORT)/'
	$(CURL_CMD) -D - -o /dev/null \
		'$(URL_ROOT)/admin/' \
		| grep -Eiq '^location: /admin/login/\?next=/admin/'
	$(CURL_CMD) -D - -o /dev/null \
		'$(URL_ROOT)/admin/login/' \
		| grep -Eiq '^set-cookie: csrftoken=.*; secure(;|[[:space:]]*$$)'
endif
	@$(call RECORD_EPHEMERAL_CHECK,runtime-check)

.PHONY: verify-monitoring-config
verify-monitoring-config: prepare-ephemeral ## Validate the optional monitoring Compose profile
	$(COMPOSE_EPHEMERAL) $(if $(MONITORING_COMPOSE_FILE),-f $(MONITORING_COMPOSE_FILE)) --profile monitoring config --quiet

.PHONY: integration-test-ephemeral
integration-test-ephemeral: wait ## Check database writes and file delivery in the ephemeral release
	$(COMPOSE_EPHEMERAL) exec -T $(APPLICATION_SERVICE) python -m app.manage test_deployment
	$(if $(EPHEMERAL_MEDIA_SMOKE),$(COMPOSE_EPHEMERAL) exec -T $(APPLICATION_SERVICE) \
		sh -c "printf 'MEDIA_OK\\n' > $(EPHEMERAL_MEDIA_SMOKE)")
	@set -eo pipefail; \
		$(COMPOSE_EPHEMERAL) stop $(APPLICATION_SERVICE); \
		trap '$(COMPOSE_EPHEMERAL) start $(APPLICATION_SERVICE)' EXIT; \
		$(EPHEMERAL_CURL_CMD) '$(EPHEMERAL_URL_ROOT)/static/smoketest.txt' | grep -q 'STATIC_OK'; \
		if [ -n "$(EPHEMERAL_MEDIA_SMOKE)" ]; then \
			$(EPHEMERAL_CURL_CMD) '$(EPHEMERAL_URL_ROOT)$(EPHEMERAL_MEDIA_SMOKE)' | grep -q 'MEDIA_OK'; \
		fi
	@$(call RECORD_EPHEMERAL_CHECK,integration-check)

.PHONY: prepare-ephemeral
prepare-ephemeral: ## Prepare isolated, non-secret release smoke-test configuration
	@mkdir -p "$(dir $(EPHEMERAL_ENV_FILE))publication" "$(EPHEMERAL_CERTS_PATH)"
	@chmod 2770 "$(dir $(EPHEMERAL_ENV_FILE))publication"
	@printf '%s\n' \
		'DJANGO_SECRET_KEY=release-ci-only-abcdefghijklmnopqrstuvwxyz-0123456789-ABCDEFGHIJKLMNOPQRSTUVWXYZ' \
		'DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,$(HOST_INGRESS_HOST)' \
		'DJANGO_CSRF_TRUSTED_ORIGINS=https://$(HOST_INGRESS_HOST)' \
		'POSTGRES_USER=app' \
		'POSTGRES_PASSWORD=release-ci-only' \
		'POSTGRES_DB=app' \
		'DATABASE_URL=postgresql://app:release-ci-only@db:5432/app' \
		'BACKUP_PASSWORD=ephemeral-only' \
		'BACKUP_PUBLICATION_PATH=$(dir $(EPHEMERAL_ENV_FILE))publication' \
		'BACKUP_RUNTIME_GID=$(shell id -g)' \
		> "$(EPHEMERAL_ENV_FILE)"
	@if [ ! -f "$(EPHEMERAL_CERTS_PATH)/server.key" ] || \
		! openssl x509 -in "$(EPHEMERAL_CERTS_PATH)/server.crt" -noout -checkend 3600 >/dev/null 2>&1; then \
		openssl req -x509 -nodes -newkey rsa:2048 \
			-keyout "$(EPHEMERAL_CERTS_PATH)/server.key" \
			-out "$(EPHEMERAL_CERTS_PATH)/server.crt" \
			-days 1 -subj '/CN=$(HOST_INGRESS_HOST)' \
			-addext 'subjectAltName=DNS:$(HOST_INGRESS_HOST),IP:127.0.0.1,DNS:localhost'; \
	fi

.PHONY: .check-ephemeral-release
.check-ephemeral-release: prepare-ephemeral
	@set -o pipefail; $(call RELEASE_RUNTIME_IMAGES,$(COMPOSE_EPHEMERAL)) >/dev/null

initialize-ephemeral: .check-ephemeral-release ## Initialize test data through the recorded-release workflow
	$(MAKE) initialize-release 'COMPOSE=$(COMPOSE_EPHEMERAL)' RELEASE_PULL=true

up-ephemeral: .check-ephemeral-release ## Start the recorded release with test-environment inputs
	$(MAKE) deploy-release 'COMPOSE=$(COMPOSE_EPHEMERAL)' RELEASE_PULL=true

down-ephemeral: ## Stop ephemeral services while preserving test volumes

logs-ephemeral: ## Follow recent ephemeral logs

RELEASE_RUNTIME_IMAGES = test -f "$(RELEASE_FILE)" || { \
	printf 'Release manifest missing: %s\nRun make build for this checkout, or set RELEASE_FILE to an existing manifest for this revision.\n' "$(RELEASE_FILE)" >&2; \
	exit 1; \
	}; $(1) config --format json | \
	python3 "$(SCAFFOLD_ROOT)scripts/check_release_images.py" --manifest "$(RELEASE_FILE)" \
	--profile "$(SCAFFOLD_PROFILE)" $(if $(BACKUP_BUILD_COMMAND),--require-backup) \
	--deployment-services "$(APPLICATION_SERVICE)" "$(PROD_WEB_SERVICE)"
PROD_RUNTIME_IMAGES = $(call RELEASE_RUNTIME_IMAGES,$(COMPOSE_PROD))
PROD_INPUT_CHECK = --validate-prod-config "$(HOST_INGRESS)" "$(PREPARE_PUBLIC_HOST)"
CHECK_PROD_TLS = if [ "$(HOST_INGRESS)" != "1" ]; then \
	test -f deploy/nginx/certs/server.key && \
	openssl x509 -in deploy/nginx/certs/server.crt -noout -checkend 0 >/dev/null || \
	{ echo 'Install valid production TLS inputs, or set LOCAL_TLS=1 in the production env file and run make prepare-prod for the local dummy' >&2; exit 1; }; fi
PROD_RELEASE_HISTORY = set -e -o pipefail; runtime_images="$$( $(PROD_RUNTIME_IMAGES) $(PROD_INPUT_CHECK) )"; \
	python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" \
		"$(DEPLOYMENT_STATE_DIR)" "$(PROJECT_NAME)" --manifest "$(RELEASE_FILE)" \
		--compose-project "$(PROD_COMPOSE_PROJECT)" --runtime-images "$$runtime_images"
PROD_PROMOTION_FLAGS = --promotion-services "$(APPLICATION_SERVICE)" "$(PROD_WEB_SERVICE)" $(if $(filter immutable-backup,$(SCAFFOLD_BACKUP_PROFILE)),--backup)
# MAKE_COMMAND avoids marking the history wrapper recursive during --dry-run.
RUN_PROD_RELEASE = $(PROD_RELEASE_HISTORY) \
		$(2) --deploy "$(MAKE_COMMAND)" $(1) \
		'COMPOSE=$(COMPOSE_PROD)' RELEASE_PULL=true

up-prod: ## Deploy the recorded production release using prepared inputs and local images
	@$(CHECK_PROD_TLS)
	@$(call RUN_PROD_RELEASE,deploy-release,$(PROD_PROMOTION_FLAGS))

.PHONY: up-prod-db
up-prod-db: ## Start only the prepared production database and wait for readiness
	@set -o pipefail; $(PROD_RUNTIME_IMAGES) $(PROD_INPUT_CHECK) --only-service db >/dev/null
	$(COMPOSE_PROD) up -d --wait --no-deps --no-build --pull never db

.PHONY: history-prod
history-prod: ## List recorded production deployments
	@python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" "$(DEPLOYMENT_STATE_DIR)" "$(PROJECT_NAME)"

.PHONY: prepare-dev .prepare-dev prepare-prod .prepare-prod
prepare-dev: ## Prepare and validate private development inputs without starting services
prepare-dev: CHECKED_ENV = DEV
prepare-dev: check-project
prepare-dev: PREPARE_ENV_FILE = $(DEV_ENV_FILE)
prepare-prod: ## Prepare and validate private production inputs without starting services
prepare-prod: PREPARE_ENV_FILE = $(PROD_ENV_FILE)
prepare-prod: PREPARE_TLS_MODE = PROD_ENV_FILE="$(PROD_ENV_FILE)" python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --tls-mode "$(HOST_INGRESS)" "$(LOCAL_TLS)"
prepare-dev prepare-prod:
	@bash "$(SCAFFOLD_ROOT)deploy/setup-env.sh" "$(PREPARE_ENV_FILE)" "$(SCAFFOLD_ROOT)deploy/.env.$(@:prepare-%=%).example"
	@$(PREPARE_TLS_MODE)
	@$(MAKE) --no-print-directory -f "$(SCAFFOLD_ROOT)Makefile" .$@

.prepare-dev:
	@prepare_interactive=0; \
		if [ -t 0 ]; then prepare_interactive=1; fi; \
		PREPARE_INTERACTIVE=$$prepare_interactive DEV_COMPOSE_PROFILES="$(DEV_COMPOSE_PROFILES)" \
		DEV_COMPOSE_PROJECT="$(DEV_COMPOSE_PROJECT)" \
		SCAFFOLD_BACKUP_PROFILE="$(SCAFFOLD_BACKUP_PROFILE)" \
		python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --backup-inputs "$(DEV_ENV_FILE)" \
		"$(MAKE_COMMAND)" --no-print-directory -f "$(SCAFFOLD_ROOT)Makefile" .dev-compose-config

.PHONY: .dev-compose-config
.dev-compose-config:
	@$(COMPOSE_DEV) config --format json

.prepare-prod:
	@set -o pipefail; prepare_interactive=0; \
		if [ -t 0 ]; then prepare_interactive=1; fi; \
		if [ "$(HOST_INGRESS)" = "1" ]; then \
			PREPARE_INTERACTIVE=$$prepare_interactive PROD_ENV_FILE="$(PROD_ENV_FILE)" HOST_INGRESS_PORT="$(HOST_INGRESS_PORT)" \
			python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --ingress-port || exit 1; \
		fi; \
		if [ "$(SCAFFOLD_BACKUP_PROFILE)" != "none" ]; then \
			PREPARE_INTERACTIVE=$$prepare_interactive PROD_ENV_FILE="$(PROD_ENV_FILE)" \
			python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --backup-path || exit 1; \
		fi; \
		$(COMPOSE_PROD_WITHOUT_MANIFEST) config --format json 2>/dev/null | \
		PREPARE_INTERACTIVE=$$prepare_interactive PROD_ENV_FILE="$(PROD_ENV_FILE)" HOST_INGRESS="$(HOST_INGRESS)" HOST_INGRESS_HOST="$(PREPARE_PUBLIC_HOST)" \
		python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" "$(APPLICATION_SERVICE)"
	# Self-signed certificate renewal is explicitly local-only.
	@if [ "$(HOST_INGRESS)" = "1" ]; then \
		echo "Host ingress owns TLS; skipping application certificate generation"; \
	elif [ "$(LOCAL_TLS)" = "1" ]; then \
		if [ ! -f deploy/nginx/certs/server.key ] || \
			! openssl x509 -in deploy/nginx/certs/server.crt -noout -checkend 86400 >/dev/null 2>&1; then \
			umask 077; mkdir -p deploy/nginx/certs; \
			openssl req -x509 -nodes -newkey rsa:2048 \
				-keyout deploy/nginx/certs/server.key -out deploy/nginx/certs/server.crt \
				-days 365 -subj '/CN=$(HOST_INGRESS_HOST)' \
				-addext 'subjectAltName=DNS:$(HOST_INGRESS_HOST),IP:127.0.0.1,DNS:localhost' || exit 1; \
		fi; \
		echo 'Local TLS certificate ready for $(HOST_INGRESS_HOST), localhost and 127.0.0.1'; \
	else \
		$(CHECK_PROD_TLS); \
	fi
	@umask 077; python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" \
		--deployment-state "$(DEPLOYMENT_STATE_DIR)" "$(PROJECT_NAME)"

.PHONY: migrations migrations-check migrate superuser shell
migrations: ## Create migrations for intentional model changes
	$(DJANGO_DEV_MANAGE) makemigrations

migrations-check: ## Reject model changes without migrations
	$(call DJANGO_DEV_MANAGE,$(SOURCE_CHECK_ARGS)) makemigrations --check --dry-run

migrate: ## Apply development database migrations
	$(DJANGO_DEV_MANAGE) migrate

superuser: migrate ## Migrate, then create an interactive Django superuser (development only)
	$(DJANGO_DEV_MANAGE) createsuperuser

shell: ## Open the Django shell (development only)
	$(DJANGO_DEV_MANAGE) shell

ifneq ($(SCAFFOLD_BACKUP_PROFILE),none)
include $(SCAFFOLD_ROOT)profiles/$(SCAFFOLD_BACKUP_PROFILE)/profile.mk
endif

include $(SCAFFOLD_ROOT)profiles/release-transport.mk
