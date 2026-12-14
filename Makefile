SCAFFOLD_ROOT := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))
include $(SCAFFOLD_ROOT).scaffold-profile
SHELL := /bin/bash
PROJECT_NAME ?= $(notdir $(CURDIR))
DIFF_BASE ?= origin/main
COMPOSE_PROJECT_DEV ?= $(PROJECT_NAME)-dev
COMPOSE_PROJECT_PROD ?= $(PROJECT_NAME)-prod
COMPOSE_PROJECT_EPHEMERAL ?= $(PROJECT_NAME)-ephemeral
RELEASE_IMAGE_PREFIX ?= local/$(PROJECT_NAME)
RELEASE_REVISION ?= $(shell git rev-parse HEAD)
RELEASE_BACKEND_TAG ?= $(RELEASE_IMAGE_PREFIX)-backend:$(RELEASE_REVISION)
RELEASE_WEB_TAG ?= $(RELEASE_IMAGE_PREFIX)-web:$(RELEASE_REVISION)
RELEASE_BACKUP_TAG ?= $(RELEASE_IMAGE_PREFIX)-backup:$(RELEASE_REVISION)
RELEASE_FILE ?= deploy/releases/$(RELEASE_REVISION).env
RELEASE_PLATFORM ?=
UV_IMAGE ?= ghcr.io/astral-sh/uv:0.8.17-python3.12-bookworm-slim@sha256:c6fad5e08092142ea53fc03cbebb6304c5d06a25dd53ab450114f6c5f03376a7
SCAFFOLD_BACKUP_PROFILE ?= immutable-backup
CI_BACKUP_PROFILES ?= immutable-backup
DEFAULT_ENV_FILE_DEV := deploy/.env.dev
DEFAULT_ENV_FILE_PROD := deploy/.env.prod
DEFAULT_ENV_FILE_EPHEMERAL := $(CURDIR)/.tmp/ephemeral.env
ENV_FILE_DEV ?= $(DEFAULT_ENV_FILE_DEV)
ENV_FILE_PROD ?= $(DEFAULT_ENV_FILE_PROD)
ENV_FILE_EPHEMERAL ?= $(DEFAULT_ENV_FILE_EPHEMERAL)
-include $(ENV_FILE_DEV)
# Save the dev URL before loading production settings.
DATABASE_URL_DEV := $(DATABASE_URL)
-include $(ENV_FILE_PROD)
DEPLOYMENT_STATE_DIR ?= $(or $(XDG_STATE_HOME),$(HOME)/.local/state)/dev-scaffold
RELEASE_PULL ?= $(COMPOSE) pull $(APPLICATION_SERVICE) $(RELEASE_WEB_SERVICE)$(if $(BACKUP_BUILD_COMMAND), backup)
RUN_RELEASE = $(COMPOSE) run --rm --no-deps$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS)) $(APPLICATION_SERVICE)
MIGRATE_RELEASE = $(RUN_RELEASE) python -m app.manage migrate
# Resolve production configuration before a release manifest or its images exist.
RELEASE_CONFIG_IMAGES = RELEASE_BACKEND_IMAGE=$(RELEASE_BACKEND_TAG) RELEASE_WEB_IMAGE=$(RELEASE_WEB_TAG) \
	RELEASE_IMAGE_PREFIX=$(RELEASE_IMAGE_PREFIX) RELEASE_REVISION=$(RELEASE_REVISION) \
	$(if $(RELEASE_BACKUP_IMAGE),RELEASE_BACKUP_IMAGE="$(RELEASE_BACKUP_IMAGE)")
HOST_INGRESS ?= 1
LOCAL_TLS ?= 0
# Capture tenant/operator input before the smoke-test placeholder default.
PREPARE_PUBLIC_HOST := $(HOST_INGRESS_HOST)
HOST_INGRESS_HOST ?= 127.0.0.1
APP_HOST ?= 127.0.0.1
HTTP_PORT_DEV ?= 8080
HTTP_PORT_EPHEMERAL ?= 18082
HTTPS_PORT_PROD ?= 18443
HTTPS_PORT_EPHEMERAL ?= 18445
URL_ROOT_DEV ?= http://127.0.0.1:$(HTTP_PORT_DEV)
CURL_FLAGS ?= -H 'Host: $(APP_HOST)'
ifdef RELEASE_HTTP_PORT
HOST_INGRESS_PORT ?= $(RELEASE_HTTP_PORT)
endif
ifeq ($(HOST_INGRESS),1)
URL_ROOT_PROD ?= https://$(HOST_INGRESS_HOST)
else
URL_ROOT_PROD ?= https://127.0.0.1:$(HTTPS_PORT_PROD)
HTTPS_CA_PROD ?= deploy/nginx/certs/server.crt
endif

.PHONY: profiles
profiles:
	@python3 "$(SCAFFOLD_ROOT)scripts/profile_metadata.py" --application '$(SCAFFOLD_PROFILE)' \
		--backup '$(SCAFFOLD_BACKUP_PROFILE)' --applications $(CI_PROFILES) \
		--backups $(CI_BACKUP_PROFILES)

UV_RUN = uv run --project $(CONTAINER_PYTHON_PROJECT_DIR)
PRECOMMIT_CONFIG := .pre-commit-config.yaml
GIT_COMMON_DIR ?= $(shell git rev-parse --path-format=absolute --git-common-dir)
HOST_UID ?= $(shell id -u)
HOST_GID ?= $(shell id -g)
INGRESS_PORT_PROD = $(HOST_INGRESS_PORT)
INGRESS_PORT_EPHEMERAL = $(HTTP_PORT_EPHEMERAL)
COMPOSE_CONTEXT = $(or $(SELECTED_ENV),$(TOOLING_CONTEXT))
COMPOSE_ENV_FILE = $(ENV_FILE_$(COMPOSE_CONTEXT))
COMPOSE_PRIVATE_INPUT = --env-file "$(or $(COMPOSE_ENV_FILE),$(error Set ENV_FILE_$(COMPOSE_CONTEXT) to a prepared env file))"
COMPOSE_RELEASE_INPUT = $(if $(filter release,$(COMPOSE_MODE)), --env-file $(RELEASE_FILE))
COMPOSE_PROFILE_FLAGS = $(if $(COMPOSE_PROFILES_$(COMPOSE_CONTEXT)), $(addprefix --profile ,$(COMPOSE_PROFILES_$(COMPOSE_CONTEXT))))
COMPOSE_COMMAND = $(if $(COMPOSE_PROJECT_$(COMPOSE_CONTEXT)),,$(error Select a supported environment))$(if $(filter config,$(COMPOSE_MODE)),$(RELEASE_CONFIG_IMAGES) )COMPOSE_PROJECT_NAME=$(COMPOSE_PROJECT_$(COMPOSE_CONTEXT)) \
	APP_HOST=$(APP_HOST) DEV_HTTP_PORT=$(HTTP_PORT_DEV) \
	GIT_COMMON_DIR="$(GIT_COMMON_DIR)" HOST_UID=$(HOST_UID) HOST_GID=$(HOST_GID) \
	$(if $(HTTPS_PORT_$(SELECTED_ENV)),HTTPS_PORT=$(HTTPS_PORT_$(SELECTED_ENV))) \
	$(if $(INGRESS_PORT_$(SELECTED_ENV)),HOST_INGRESS_PORT=$(INGRESS_PORT_$(SELECTED_ENV))) \
	$(if $(CERTS_PATH_$(SELECTED_ENV)),INGRESS_CERTS_PATH="$(CERTS_PATH_$(SELECTED_ENV))") \
	$(if $(COMPOSE_ENV_FILE),ENV_FILE=$(abspath $(COMPOSE_ENV_FILE))) \
	docker compose --project-directory $(COMPOSE_PROJECT_DIR) $(addprefix -f ,$(COMPOSE_FILES_$(COMPOSE_CONTEXT)))$(COMPOSE_PROFILE_FLAGS) $(COMPOSE_PRIVATE_INPUT)$(COMPOSE_RELEASE_INPUT)
COMPOSE_PROJECT_TOOLING = $(COMPOSE_PROJECT_DEV)
ENV_FILE_TOOLING = $(ENV_FILE_DEV)
COMPOSE_FILES_TOOLING = $(SOURCE_COMPOSE_FILES)
RUN_BACKEND_MAKE = $(COMPOSE) run --rm --workdir /workspace/backend --env REPO_DIR=/workspace $(RUN_FLAGS) \
	$(APPLICATION_SERVICE) make --no-print-directory -f /workspace/Makefile SCAFFOLD_PROFILE=$(SCAFFOLD_PROFILE)
DJANGO_MANAGE = $(COMPOSE) run --rm$(if $(RUN_FLAGS), $(RUN_FLAGS)) --workdir $(CONTAINER_PYTHON_PROJECT_DIR) \
	$(APPLICATION_SERVICE) $(UV_RUN) python -m app.manage

include $(SCAFFOLD_ROOT)profiles/$(SCAFFOLD_PROFILE)/profile.mk

.DEFAULT_GOAL := help
.PHONY: setup setup-backend
setup: setup-backend ## Prepare Docker development dependencies from committed lockfiles
setup-backend:
	$(COMPOSE) build $(APPLICATION_SERVICE)

.PHONY: build
RELEASE_RUNTIME_FILES = $(sort $(foreach environment,$(RUNTIME_ENVIRONMENTS),$(COMPOSE_FILES_$(environment))) $(STANDALONE_COMPOSE_FILE))
build download: RUNTIME_ENVIRONMENTS = PROD EPHEMERAL
build: BACKUP_BUILD_CONTEXT = $$context
build: BACKUP_BUILD_REVISION = $$head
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
		$(if $(BACKUP_BUILD_COMMAND),$(BACKUP_BUILD_COMMAND);) \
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
		$(if $(BACKUP_BUILD_COMMAND),--backup) $(RELEASE_RUNTIME_FILES)

download-latest: ## Check out the newest successful main release and download its recorded images
	@python3 "$(SCAFFOLD_ROOT)scripts/download_release.py" --latest "$(MAKE_COMMAND)"

.PHONY: image-check
image-check: ## Validate recorded application images and report installed versions
	@python3 "$(SCAFFOLD_ROOT)scripts/check_release_images.py" --manifest "$(RELEASE_FILE)" \
		--profile "$(SCAFFOLD_PROFILE)" $(if $(RELEASE_PLATFORM),--platform "$(RELEASE_PLATFORM)") \
		$(if $(BACKUP_BUILD_COMMAND),--require-backup) \
		$(if $(RELEASE_BACKEND_USER),--backend-user "$(RELEASE_BACKEND_USER)") \
		$(if $(RELEASE_WEB_USER),--web-user "$(RELEASE_WEB_USER)")

.PHONY: .ci-release
ci-ephemeral: CI_ENV = ephemeral
ci-ephemeral: ## Check source and exercise the recorded release in disposable Compose
ci-%: .ci-release ;
.ci-release:
	@test -n "$(CI_ENV)"
	$(MAKE) prepare-dev
	$(MAKE) setup
	$(MAKE) check
	$(MAKE) build
	$(MAKE) image-check
	@trap 'status=$$?; $(MAKE) rm-$(CI_ENV) HOST_INGRESS=0 || { if [ "$$status" -eq 0 ]; then exit 1; fi; }; exit "$$status"' EXIT; \
		$(MAKE) up-$(CI_ENV) HOST_INGRESS=0 && \
		$(MAKE) integration-test-$(CI_ENV) HOST_INGRESS=0 && \
		$(MAKE) verify-$(CI_ENV) HOST_INGRESS=0 && \
		$(MAKE) down-$(CI_ENV) HOST_INGRESS=0 && \
		$(MAKE) up-$(CI_ENV) HOST_INGRESS=1 && \
		$(MAKE) verify-$(CI_ENV) HOST_INGRESS=1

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
	$(COMPOSE) run --rm --no-deps --workdir /workspace \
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

.PHONY: .rollback
rollback-prod: SELECTED_ENV = PROD
rollback-prod: ## Restore the previous production release and snapshot; requires CONFIRM=rollback-prod
rollback-%: .rollback ;
.rollback:
	@python3 "$(SCAFFOLD_ROOT)scripts/rollback_prod.py" "$(DEPLOYMENT_STATE_DIR)" "$(PROJECT_NAME)" \
		"$(COMPOSE_PROJECT_$(SELECTED_ENV))" "$(MAKE_COMMAND)" --confirm "$(CONFIRM)" \
		$(if $(filter command environment,$(origin RELEASE_REVISION)),--revision "$(RELEASE_REVISION)") \
		$(if $(filter command environment,$(origin BACKUP_SNAPSHOT)),--snapshot "$(BACKUP_SNAPSHOT)")

shell-dev: ## Shell into the development application container
shell-prod: ## Shell into the production application container
shell-%: .shell-% ;
.shell-%: .force
	$(COMPOSE) exec $(APPLICATION_SERVICE) bash

.PHONY: .migrate-release
.migrate-release: COMPOSE =
.migrate-release:
	$(if $(strip $(COMPOSE)),,@echo 'Set COMPOSE to the intended release Compose command' >&2; exit 1)
	$(MIGRATE_RELEASE)

MONITOR_TARGETS := monitor-check-dev monitor-check-prod monitor-check-ephemeral
EXTERNAL_MONITOR_TARGETS := monitor-check-external-dev monitor-check-external-prod monitor-check-external-ephemeral
MONITOR_LOG_TARGETS := logs-dev-monitor logs-prod-monitor logs-ephemeral-monitor
monitor-check-prod: ## Run operational checks once and report their state
monitor-check-dev: ## Run operational checks on development
monitor-check-ephemeral: ## Run operational checks on the disposable release
.monitor-check-%: .force
	$(COMPOSE) run --rm $(APPLICATION_SERVICE) python -m app.manage monitor_operational_integrity

monitor-check-external-prod: ## Run checks once through the external monitoring profile
monitor-check-external-dev: ## Run checks through the development external monitoring profile
monitor-check-external-ephemeral: ## Run checks through the disposable external monitoring profile
monitor-check-external-%: .external-monitor-check-% ;
.external-monitor-check-%: .force
	MONITOR_SECRETS_DIR="$(abspath deploy/secrets)" $(COMPOSE) \
		-f $(if $(MONITORING_COMPOSE_FILE),$(MONITORING_COMPOSE_FILE),deploy/docker-compose.external-monitoring.yml) --profile monitoring \
		run --rm monitor python -m app.manage monitor_operational_integrity

logs-prod-monitor: ## Follow the unattended production monitor
logs-dev-monitor: ## Follow the development monitor
logs-ephemeral-monitor: ## Follow the disposable release monitor
logs-%-monitor: .logs-monitor-% ;
.logs-monitor-%: .force
	$(COMPOSE) --profile monitoring logs -f monitor

.PHONY: coverage coverage-backend coverage-in-container
# Source checks use Django's fallback settings without the Compose dev database.
SOURCE_CHECK_ARGS := --no-deps --env DATABASE_URL=
coverage: coverage-backend ## Run tests and enforce coverage in Docker
coverage-backend:
	$(RUN_BACKEND_MAKE) \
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
	$(COMPOSE) run --rm --no-deps \
		--env DJANGO_SETTINGS_MODULE=app.project.settings.prod \
		--env DJANGO_SECRET_KEY=check-only-abcdefghijklmnopqrstuvwxyz-0123456789-ABCDEFGHIJKLMNOPQRSTUVWXYZ \
		--env DATABASE_URL=postgresql://app:app@db:5432/app \
		$(APPLICATION_SERVICE) $(UV_RUN) python -m app.manage check --deploy

.PHONY: lint lint-backend lint-backend-in-container
lint: lint-backend ## Run lint checks in Docker
lint-backend:
	$(RUN_BACKEND_MAKE) lint-backend-in-container

lint-backend-in-container:
	$(UV_RUN) python /workspace/backend/scripts/check_no_any.py
	$(UV_RUN) ruff check --config /workspace/backend/pyproject.toml .

.PHONY: typecheck typecheck-backend typecheck-backend-in-container
typecheck: typecheck-backend ## Run type checks in Docker
typecheck-backend:
	$(RUN_BACKEND_MAKE) typecheck-backend-in-container

typecheck-backend-in-container:
	$(UV_RUN) mypy --config-file /workspace/backend/pyproject.toml .

.PHONY: test test-in-container test-backend test-backend-in-container
test: test-backend ## Run tests in Docker
test-backend:
	$(RUN_BACKEND_MAKE) test-backend-in-container

test-in-container: test-backend-in-container
test-backend-in-container:
	cd "$(SCAFFOLD_ROOT)backend" && $(UV_RUN) pytest -q -c "$(SCAFFOLD_ROOT)$(PYTHON_PROJECT_DIR)/pyproject.toml"

.PHONY: format format-check format-check-backend
RUFF = $(COMPOSE) run --rm --no-deps --workdir /workspace/backend $(APPLICATION_SERVICE) $(UV_RUN) ruff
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

COMPOSE = $(COMPOSE_COMMAND)
URL_ROOT ?= $(URL_ROOT_$(SELECTED_ENV))
CURL_CMD = curl -fsS $(if $(HTTPS_ONLY_$(SELECTED_ENV)),--proto '=https' --proto-redir '=https' -L) \
	$(if $(HTTPS_CA_$(SELECTED_ENV)),--cacert '$(HTTPS_CA_$(SELECTED_ENV))') \
	$(if $(SMOKE_HOST_$(SELECTED_ENV)),-H 'Host: $(SMOKE_HOST_$(SELECTED_ENV))') \
	$(if $(FORWARDED_PROTO_$(SELECTED_ENV)),-H 'X-Forwarded-Proto: $(FORWARDED_PROTO_$(SELECTED_ENV))') $(SMOKE_FLAGS)
HTTPS_ONLY_PROD := 1
down-dev rm-dev logs-dev ps-dev wait-dev verify-dev .dev-compose-config: SELECTED_ENV = DEV
setup-backend precommit-backend coverage-backend lint-backend typecheck-backend test-backend format format-check-backend django-check migrations migrations-check: TOOLING_CONTEXT = TOOLING
shell-dev up-dev migrate-dev superuser-dev django-shell-dev: SELECTED_ENV = DEV
monitor-check-dev monitor-check-external-dev logs-dev-monitor: SELECTED_ENV = DEV
monitor-check-ephemeral monitor-check-external-ephemeral logs-ephemeral-monitor: SELECTED_ENV = EPHEMERAL
monitor-check-ephemeral monitor-check-external-ephemeral logs-ephemeral-monitor: COMPOSE_MODE = release
coverage-backend migrations-check: RUN_FLAGS = $(SOURCE_CHECK_ARGS)
lint-backend typecheck-backend: RUN_FLAGS = --no-deps
test-backend: RUN_FLAGS = --env PYTEST_ADDOPTS
wait-dev verify-dev: SMOKE_FLAGS = $(CURL_FLAGS)
down-prod rm-prod logs-prod ps-prod wait-prod verify-prod .prod-compose-config: SELECTED_ENV = PROD
down-ephemeral rm-ephemeral logs-ephemeral ps-ephemeral wait-ephemeral verify-ephemeral integration-test-ephemeral restart-ephemeral: SELECTED_ENV = EPHEMERAL
down-prod rm-prod down-ephemeral rm-ephemeral .prod-compose-config: COMPOSE_MODE = config
logs-prod ps-prod wait-prod verify-prod logs-ephemeral ps-ephemeral wait-ephemeral verify-ephemeral integration-test-ephemeral: COMPOSE_MODE = release
shell-prod monitor-check-prod monitor-check-external-prod logs-prod-monitor restart-prod .check-restart-prod initialize-prod migrate-prod up-prod up-prod-db: SELECTED_ENV = PROD
shell-prod monitor-check-prod monitor-check-external-prod logs-prod-monitor restart-prod .check-restart-prod initialize-prod migrate-prod up-prod up-prod-db: COMPOSE_MODE = release
initialize-ephemeral migrate-ephemeral up-ephemeral verify-monitoring-config-ephemeral: SELECTED_ENV = EPHEMERAL
initialize-ephemeral migrate-ephemeral up-ephemeral verify-monitoring-config-ephemeral restart-ephemeral: COMPOSE_MODE = release

.PHONY: .force
.SECONDARY:
.force:

.down-%: .check-project-%
	$(COMPOSE) down --remove-orphans

.logs-%: .force
	$(COMPOSE) logs -f --tail=200

ps-%: .ps-% ;
.ps-%: .force
	$(COMPOSE) ps

wait-%: .wait-% ;
.wait-%: .force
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

wait-dev: ## Wait for development health
wait-prod: ## Wait for production health

verify-dev: ## Check development health, static delivery, and homepage
verify-prod: ## Check production health, static delivery, and homepage over HTTPS
.verify-http-%: .wait-%
	$(CURL_CMD) "$(URL_ROOT)/api/healthz" >/dev/null
	$(CURL_CMD) "$(URL_ROOT)/static/smoketest.txt" >/dev/null
	$(CURL_CMD) "$(URL_ROOT)/" | grep -qi '$(SMOKE_HOME_PATTERN)'

restart-dev: SELECTED_ENV = DEV
restart-dev: ## Restart development services
restart-prod: ## Restart production services
restart-ephemeral: ## Restart the disposable release
restart-%: .restart-% ;
.restart-%: .check-restart-% .force
	$(MAKE) down-$*
	$(MAKE) up-$*

.check-restart-%: .force
	@$(RESTART_TLS_CHECK)
	@$(RESTART_CHECK)

up-dev: DEPLOY_COMMAND = env $(COMPOSE) up -d --build
up-dev: ## Build and start development services

down-dev: ## Stop development services and orphans while preserving volumes

logs-dev: ## Follow recent development logs

ps-dev: ## List development containers
ps-prod: ## List production containers
ps-ephemeral: ## List ephemeral containers

down-prod: ## Stop production services while preserving volumes

.PHONY: check-project
rm-dev: CHECKED_ENV = DEV
rm-dev: RM_EXTRA_DEFAULT_ITEMS = volumes sqlite legacy-backups
rm-dev: ## Remove selected development resources listed in CONFIRM

HISTORY_COMMAND = python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" "$(DEPLOYMENT_STATE_DIR)" "$(PROJECT_NAME)"
RM_STATE_COMMAND = $(HISTORY_COMMAND) --environment "$(REMOVE_ENV)"
RM_DOWN = $(COMPOSE) --profile '*' down $(if $(filter volumes,$(CONFIRM)),-v )--remove-orphans
RM_DEFAULT_ENV = $(DEFAULT_ENV_FILE_$(SELECTED_ENV))
rm-prod: CHECKED_ENV = PROD
RM_DEFAULT_ITEMS = containers release-records env caches $(RM_EXTRA_DEFAULT_ITEMS)
RM_ITEMS = $(RM_DEFAULT_ITEMS)
rm-prod: RM_ITEMS = $(RM_DEFAULT_ITEMS) volumes
rm-prod: RM_HELP = https://github.com/animan1/dev-scaffold/blob/main/docs/makefile-workflows.md\#production-cleanup
rm-prod: ## Remove selected production resources listed in CONFIRM

RM_STATE_WRAPPER = $(RM_STATE_COMMAND) $(if $(filter release-records,$(CONFIRM)),,--keep-release-records) --remove env
rm-%: .remove-% ;
.remove-%: .force
	@$(if $(and $(strip $(CONFIRM)),$(if $(filter-out $(RM_ITEMS),$(CONFIRM)),,yes)),true,echo 'Run make rm-$(REMOVE_ENV) CONFIRM="$(RM_DEFAULT_ITEMS)" or list only the items to remove.' >&2; $(if $(RM_HELP),echo 'See $(RM_HELP) for database and backup cleanup.' >&2;) exit 1)
	@$(if $(and $(filter volumes,$(CONFIRM)),$(if $(filter containers,$(CONFIRM)),,yes)),echo 'Include containers in CONFIRM when removing volumes.' >&2; exit 1,true)
	@$(MAKE) check-project CHECKED_ENV="$(CHECKED_ENV)"
	@$(if $(filter containers,$(CONFIRM)),$(RM_STATE_WRAPPER) $(RM_DOWN),$(if $(filter release-records,$(CONFIRM)),$(RM_STATE_WRAPPER) true))
	@$(if $(filter caches,$(CONFIRM)),$(RM_DEPENDENCY_CACHE))
	@$(if $(filter sqlite,$(CONFIRM)),rm -f -- backend/src/app/db.sqlite3 backend/src/app/db.sqlite3-journal backend/src/app/db.sqlite3-wal backend/src/app/db.sqlite3-shm)
	@$(if $(filter legacy-backups,$(CONFIRM)),if [ ! -L .local ]; then rm -rf -- .local/backups-dev .local/backups-dev.password .local/recovery-dev.env; fi)
	@$(if $(and $(filter env,$(CONFIRM)),$(filter $(abspath $(RM_DEFAULT_ENV)),$(abspath $(ENV_FILE_$(CHECKED_ENV))))),rm -f -- $(RM_DEFAULT_ENV))

rm-ephemeral: CHECKED_ENV = EPHEMERAL
rm-dev: REMOVE_ENV = dev
rm-prod: REMOVE_ENV = prod
rm-ephemeral: REMOVE_ENV = ephemeral
rm-ephemeral: RM_EXTRA_DEFAULT_ITEMS = volumes
rm-ephemeral: CONFIRM = containers volumes release-records env
rm-ephemeral: ## Remove ephemeral services and disposable test volumes

CHECKED_ENV ?= $(SELECTED_ENV)
CHECKED_PROJECT = $(COMPOSE_PROJECT_$(CHECKED_ENV))
OTHER_ENVIRONMENTS = $(filter-out $(CHECKED_ENV),PROD DEV EPHEMERAL)
OTHER_PROJECTS = $(foreach environment,$(OTHER_ENVIRONMENTS),$(COMPOSE_PROJECT_$(environment)))

check-project: .check-project-selected
.check-project-%: .force
	@test -n "$(CHECKED_PROJECT)" || { echo 'Select a Compose project to check.' >&2; exit 1; }
	@$(if $(filter $(CHECKED_PROJECT),$(OTHER_PROJECTS)),echo 'The Compose project must be distinct from both $(firstword $(OTHER_ENVIRONMENTS)) and $(lastword $(OTHER_ENVIRONMENTS)).' | tr '[:upper:]' '[:lower:]' >&2; exit 1,true)

logs-prod: ## Follow recent production logs

CERTS_PATH_EPHEMERAL := $(dir $(abspath $(ENV_FILE_EPHEMERAL)))certs
SMOKE_HOST_EPHEMERAL = $(HOST_INGRESS_HOST)
RECORD_RUNTIME_CHECK = containers="$$( $(COMPOSE) ps -q $(APPLICATION_SERVICE) $(RELEASE_WEB_SERVICE) )" && \
	python3 "$(SCAFFOLD_ROOT)scripts/record_runtime_check.py" "$(RELEASE_FILE)" "$(SCAFFOLD_PROFILE)" \
		"$(COMPOSE_PROJECT_$(SELECTED_ENV))" "$(HOST_INGRESS)" "$(APPLICATION_SERVICE)" "$(RELEASE_WEB_SERVICE)" "$(RUNTIME_CHECK_KIND)" "$$containers"

verify-ephemeral: RUNTIME_CHECK_KIND = runtime-check
verify-ephemeral: VERIFY_EXTRA = .verify-ingress-ephemeral
integration-test-ephemeral: RUNTIME_CHECK_KIND = integration-check
verify-ephemeral: ## Verify the running ephemeral release in its selected ingress mode

ifeq ($(HOST_INGRESS),1)
URL_ROOT_EPHEMERAL = http://127.0.0.1:$(HTTP_PORT_EPHEMERAL)
FORWARDED_PROTO_EPHEMERAL := https
.verify-ingress-%: .check-project-%
	@set -o pipefail; $(COMPOSE) config --format json | \
		python3 "$(SCAFFOLD_ROOT)scripts/validate_ingress.py" "$(APPLICATION_SERVICE)" "$(HOST_INGRESS_HOST)"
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
URL_ROOT_EPHEMERAL = https://127.0.0.1:$(HTTPS_PORT_EPHEMERAL)
HTTPS_CA_EPHEMERAL = $(CERTS_PATH_EPHEMERAL)/server.crt
.verify-ingress-%: .check-project-%
	@curl -fsSI -H 'Host: $(HOST_INGRESS_HOST)' \
		'http://127.0.0.1:$(HTTP_PORT_$(SELECTED_ENV))/' \
		| grep -Eiq '^location: https://$(HOST_INGRESS_HOST):$(HTTPS_PORT_$(SELECTED_ENV))/'
	$(CURL_CMD) -D - -o /dev/null \
		'$(URL_ROOT)/admin/' \
		| grep -Eiq '^location: /admin/login/\?next=/admin/'
	$(CURL_CMD) -D - -o /dev/null \
		'$(URL_ROOT)/admin/login/' \
		| grep -Eiq '^set-cookie: csrftoken=.*; secure(;|[[:space:]]*$$)'
endif
	@$(RECORD_RUNTIME_CHECK)

.PHONY: .verify-monitoring-profile
verify-monitoring-config-dev: SELECTED_ENV = DEV
verify-monitoring-config-prod: SELECTED_ENV = PROD
verify-monitoring-config-prod: COMPOSE_MODE = release
verify-monitoring-config-ephemeral: ## Validate the optional monitoring Compose profile
verify-monitoring-config-%: .verify-monitoring-profile-% ;
.verify-monitoring-profile-%: prepare-%
	$(COMPOSE) $(if $(MONITORING_COMPOSE_FILE),-f $(MONITORING_COMPOSE_FILE)) --profile monitoring config --quiet

.PHONY: .integration-check
integration-test-ephemeral: ## Check database writes and file delivery in the ephemeral release
integration-test-%: .integration-check-% ;
.integration-check-%: .wait-% .check-project-%
	$(COMPOSE) exec -T $(APPLICATION_SERVICE) python -m app.manage test_deployment
	$(if $(MEDIA_SMOKE_EPHEMERAL),$(COMPOSE) exec -T $(APPLICATION_SERVICE) \
		sh -c "printf 'MEDIA_OK\\n' > $(MEDIA_SMOKE_EPHEMERAL)")
	@set -eo pipefail; \
		$(COMPOSE) stop $(APPLICATION_SERVICE); \
		trap '$(COMPOSE) start $(APPLICATION_SERVICE)' EXIT; \
		$(CURL_CMD) '$(URL_ROOT)/static/smoketest.txt' | grep -q 'STATIC_OK'; \
		if [ -n "$(MEDIA_SMOKE_EPHEMERAL)" ]; then \
			$(CURL_CMD) '$(URL_ROOT)$(MEDIA_SMOKE_EPHEMERAL)' | grep -q 'MEDIA_OK'; \
		fi
	@$(RECORD_RUNTIME_CHECK)

.PHONY: .prepare-disposable
prepare-ephemeral: SELECTED_ENV = EPHEMERAL
prepare-ephemeral: HISTORY_ENV = ephemeral
prepare-ephemeral: PREPARE_STORAGE = $(dir $(COMPOSE_ENV_FILE))publication
prepare-ephemeral: PREPARE_CERTS = $(CERTS_PATH_$(SELECTED_ENV))
prepare-ephemeral: PREPARE_TEMPLATE_INPUTS = DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,$(HOST_INGRESS_HOST) \
	DJANGO_CSRF_TRUSTED_ORIGINS=https://$(HOST_INGRESS_HOST) BACKUP_PUBLICATION_PATH="$(PREPARE_STORAGE)" BACKUP_RUNTIME_GID="$(HOST_GID)"
prepare-ephemeral: PREPARE_VALIDATE = $(HISTORY_COMMAND) --environment "$(HISTORY_ENV)" --prepare-state
prepare-ephemeral: ## Prepare isolated, non-secret release smoke-test configuration

initialize-dev: SELECTED_ENV = DEV
initialize-dev: HISTORY_ENV = dev
initialize-dev: HISTORY_FLAGS = --migration-only
initialize-dev: DEPLOY_COMMAND = env $(DJANGO_MANAGE) migrate
initialize-dev: INITIALIZE_COMMAND = $(RUN_DEPLOYMENT)
initialize-prod initialize-ephemeral: RELEASE_TARGET = initialize-release
initialize-prod initialize-ephemeral: INITIALIZE_PREFLIGHT = set -o pipefail; $(RELEASE_RUNTIME_IMAGES) >/dev/null
initialize-prod initialize-ephemeral: INITIALIZE_COMMAND = $(RECORDED_COMMAND)
initialize-dev: ## Initialize the development database
initialize-prod: ## Initialize the recorded production release
initialize-ephemeral: ## Initialize test data through the recorded-release workflow
initialize-%: .initialize-% ;
.initialize-%: prepare-% .force
	@$(INITIALIZE_PREFLIGHT)
	$(INITIALIZE_COMMAND)

up-ephemeral: ## Start the recorded release with test-environment inputs

down-ephemeral: ## Stop ephemeral services while preserving test volumes

logs-ephemeral: ## Follow recent ephemeral logs

RELEASE_RUNTIME_IMAGES = test -f "$(RELEASE_FILE)" || { \
	printf 'Release manifest missing: %s\nRun make build for this checkout, or set RELEASE_FILE to an existing manifest for this revision.\n' "$(RELEASE_FILE)" >&2; \
	exit 1; \
	}; $(COMPOSE) config --format json | \
	python3 "$(SCAFFOLD_ROOT)scripts/check_release_images.py" --manifest "$(RELEASE_FILE)" \
	--profile "$(SCAFFOLD_PROFILE)" $(if $(BACKUP_BUILD_COMMAND),--require-backup) \
	--deployment-services "$(APPLICATION_SERVICE)" "$(RELEASE_WEB_SERVICE)"
RELEASE_CONFIG_CHECK = --validate-prod-config "$(HOST_INGRESS)" "$(PREPARE_PUBLIC_HOST)"
CHECK_RELEASE_TLS = if [ "$(HOST_INGRESS)" != "1" ]; then \
	test -f deploy/nginx/certs/server.key && \
	openssl x509 -in deploy/nginx/certs/server.crt -noout -checkend 0 >/dev/null || \
	{ echo 'Install valid production TLS inputs, or set LOCAL_TLS=1 in the production env file and run make prepare-prod for the local dummy' >&2; exit 1; }; fi
RECORD_HISTORY = $(HISTORY_COMMAND) --environment "$(HISTORY_ENV)" --compose-project "$(COMPOSE_PROJECT_$(SELECTED_ENV))" --make "$(MAKE_COMMAND)" \
	$(if $(BACKUP_ENABLED_$(SELECTED_ENV)),--backup)
RECORDED_HISTORY = set -e -o pipefail; runtime_images="$$( $(RELEASE_RUNTIME_IMAGES) $(RECORDED_CONFIG_CHECK) )"; \
	$(RECORD_HISTORY) --manifest "$(RELEASE_FILE)" --runtime-images "$$runtime_images"
PROMOTION_FLAGS = --promotion-services "$(APPLICATION_SERVICE)" "$(RELEASE_WEB_SERVICE)"
# MAKE_COMMAND avoids marking the history wrapper recursive during --dry-run.
RECORDED_COMMAND = "$(MAKE_COMMAND)" $(RELEASE_TARGET) 'COMPOSE=$(COMPOSE)' RELEASE_PULL=true
RUN_DEPLOYMENT = $(if $(filter release,$(COMPOSE_MODE)),$(RECORDED_HISTORY),$(RECORD_HISTORY)) \
	$(HISTORY_FLAGS) --deploy $(DEPLOY_COMMAND)

.check-restart-prod restart-prod up-prod migrate-prod: HISTORY_ENV = prod
.check-restart-prod restart-prod up-prod migrate-prod: RECORDED_CONFIG_CHECK = $(RELEASE_CONFIG_CHECK)
up-dev migrate-dev: HISTORY_ENV = dev
up-ephemeral migrate-ephemeral: HISTORY_ENV = ephemeral
.check-restart-prod restart-prod: RESTART_TLS_CHECK = $(CHECK_RELEASE_TLS)
.check-restart-prod restart-prod: RESTART_CHECK = $(RECORDED_HISTORY) $(PROMOTION_FLAGS)
restart-ephemeral: RESTART_CHECK = set -o pipefail; $(RELEASE_RUNTIME_IMAGES) >/dev/null

migrate-dev: DEPLOY_COMMAND = env $(DJANGO_MANAGE) migrate
migrate-prod migrate-ephemeral: DEPLOY_COMMAND = $(RECORDED_COMMAND)
migrate-prod migrate-ephemeral: RELEASE_TARGET = .migrate-release
migrate-dev migrate-prod migrate-ephemeral: HISTORY_FLAGS = --migration-only
migrate-%: .migrate-% ;
.migrate-%: prepare-%
	@$(RUN_DEPLOYMENT)

up-prod up-ephemeral: DEPLOY_COMMAND = $(RECORDED_COMMAND)
up-prod up-ephemeral: RELEASE_TARGET = deploy-release
up-prod: HISTORY_FLAGS = $(PROMOTION_FLAGS)
up-prod: ## Deploy the recorded production release using prepared inputs and local images
up-prod: START_CHECK = $(CHECK_RELEASE_TLS)
up-ephemeral: START_PREPARE = prepare-ephemeral
up-prod-db: ## Start only the prepared production database and wait for readiness
up-dev-db: ## Start only the configured development PostgreSQL database
up-ephemeral-db: ## Start only the prepared disposable database and wait for readiness
up-%-db: .start-database-% ;
up-dev-db: SELECTED_ENV = DEV
up-ephemeral-db: SELECTED_ENV = EPHEMERAL
up-ephemeral-db: COMPOSE_MODE = release
up-prod-db: DATABASE_PREFLIGHT = set -o pipefail; $(RELEASE_RUNTIME_IMAGES) $(RELEASE_CONFIG_CHECK) --only-service db >/dev/null
up-ephemeral-db: DATABASE_PREFLIGHT = set -o pipefail; $(RELEASE_RUNTIME_IMAGES) --only-service db >/dev/null
up-prod-db up-ephemeral-db: DATABASE_START_FLAGS = --no-build --pull never
.start-database-%: .force
	@$(DATABASE_PREFLIGHT)
	$(COMPOSE) up -d --wait --no-deps $(DATABASE_START_FLAGS) db

history-dev: ## List recorded development deployments
history-prod: ## List recorded production deployments
history-%: .history-% ;
.history-%: .force
	@$(HISTORY_COMMAND) --environment "$*"

prepare-dev: ## Prepare and validate private development inputs without starting services
prepare-dev: SELECTED_ENV = DEV
prepare-dev: PREPARE_OPTIONS = --dev
prepare-prod: ## Prepare and validate private production inputs without starting services
prepare-prod: SELECTED_ENV = PROD
PREPARE_VALIDATE = mode=fix; if [ -t 0 ]; then mode=interactive; fi; \
	python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --env-file "$(COMPOSE_ENV_FILE)" $(PREPARE_OPTIONS) --mode "$$mode"
prepare-%: .prepare-% ;
.prepare-%: .check-project-% .force
	@$(PREPARE_TEMPLATE_INPUTS) bash "$(SCAFFOLD_ROOT)deploy/setup-env.sh" "$(COMPOSE_ENV_FILE)" "$(SCAFFOLD_ROOT)deploy/.env.$*.example"
	@$(if $(PREPARE_STORAGE),install -d -m 2770 "$(PREPARE_STORAGE)")
	@$(PREPARE_VALIDATE)
	@if [ -n "$(PREPARE_CERTS)" ]; then \
		mkdir -p "$(PREPARE_CERTS)"; \
		if [ ! -f "$(PREPARE_CERTS)/server.key" ] || \
			! openssl x509 -in "$(PREPARE_CERTS)/server.crt" -noout -checkend 3600 >/dev/null 2>&1; then \
			openssl req -x509 -nodes -newkey rsa:2048 \
				-keyout "$(PREPARE_CERTS)/server.key" -out "$(PREPARE_CERTS)/server.crt" \
				-days 1 -subj '/CN=$(HOST_INGRESS_HOST)' \
				-addext 'subjectAltName=DNS:$(HOST_INGRESS_HOST),IP:127.0.0.1,DNS:localhost'; \
		fi; \
	fi

.%-compose-config: .compose-config-% ;
.compose-config-%: .force
	@$(COMPOSE) config --format json

.PHONY: migrations migrations-check
migrations: ## Create migrations for intentional model changes
	$(DJANGO_MANAGE) makemigrations

migrations-check: ## Reject model changes without migrations
	$(DJANGO_MANAGE) makemigrations --check --dry-run

migrate-dev: ## Apply development database migrations
migrate-prod: ## Apply migrations with a backup when configured
migrate-ephemeral: ## Apply migrations to the disposable database

superuser-dev: ## Migrate, then create an interactive Django superuser
superuser-%: .superuser-% ;
.superuser-%: migrate-%
	$(DJANGO_MANAGE) createsuperuser

django-shell-dev: ## Open the development Django shell
django-shell-%: .django-shell-% ;
.django-shell-%: .force
	$(DJANGO_MANAGE) shell

ifneq ($(SCAFFOLD_BACKUP_PROFILE),none)
include $(SCAFFOLD_ROOT)profiles/$(SCAFFOLD_BACKUP_PROFILE)/profile.mk
endif

include $(SCAFFOLD_ROOT)profiles/release-transport.mk

monitor-check-%: .monitor-check-% ;
up-%: .start-% ;
down-%: .down-% ;
logs-%: .logs-% ;
verify-%: .verify-% ;
.verify-%: .verify-http-%
	$(if $(VERIFY_EXTRA),$(MAKE) $(VERIFY_EXTRA) SELECTED_ENV=$(SELECTED_ENV) COMPOSE_MODE=$(COMPOSE_MODE) RUNTIME_CHECK_KIND=$(RUNTIME_CHECK_KIND))

.start-%: .force
	$(if $(START_PREPARE),$(MAKE) $(START_PREPARE))
	@$(START_CHECK)
	@$(BACKUP_IMAGE_CHECK)
	@$(RUN_DEPLOYMENT)
