SCAFFOLD_ROOT := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))
COMMON_ENV_FILE := $(SCAFFOLD_ROOT)deploy/.env.common
EPHEMERAL_ENV_FILE ?= $(CURDIR)/.tmp/ephemeral.env
PROD_ENV_FILE ?= deploy/.env.prod
# Capture the fixture's ingress mode before loading dev and prod settings.
SAVED_PROD_ENV_FILE := $(PROD_ENV_FILE)
COMPOSE_PROJECT_NAME :=
-include $(EPHEMERAL_ENV_FILE)
EPHEMERAL_APPLICATION := $(SCAFFOLD_PROFILE)
EPHEMERAL_BACKUP := $(SCAFFOLD_BACKUP_PROFILE)
EPHEMERAL_PROJECT_INPUT := $(COMPOSE_PROJECT_NAME)
COMPOSE_PROJECT_NAME :=
PROD_ENV_FILE := $(SAVED_PROD_ENV_FILE)
DATABASE_URL :=
include $(COMMON_ENV_FILE)
SHELL := /bin/bash
PROJECT_NAME ?= $(notdir $(CURDIR))
DIFF_BASE ?= origin/main
DEV_COMPOSE_PROJECT ?= $(PROJECT_NAME)-dev
PROD_COMPOSE_PROJECT ?= $(PROJECT_NAME)-prod
EPHEMERAL_COMPOSE_PROJECT ?= $(or $(EPHEMERAL_PROJECT_INPUT),$(PROJECT_NAME)-ephemeral)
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
DEV_ENV_FILE ?= deploy/.env.dev
-include $(DEV_ENV_FILE)
DEV_COMPOSE_PROJECT := $(or $(COMPOSE_PROJECT_NAME),$(DEV_COMPOSE_PROJECT))
COMPOSE_PROJECT_NAME :=
# Save the dev host before loading production settings.
APP_HOST_DEV := $(APP_HOST)
-include $(PROD_ENV_FILE)
PROD_COMPOSE_PROJECT := $(or $(COMPOSE_PROJECT_NAME),$(PROD_COMPOSE_PROJECT))
ifneq ($(filter up-ephemeral down-ephemeral rm-ephemeral ps-ephemeral logs-ephemeral shell-ephemeral console-ephemeral initialize-ephemeral integration-test-ephemeral verify-ephemeral,$(MAKECMDGOALS)),)
SCAFFOLD_PROFILE := $(or $(EPHEMERAL_APPLICATION),$(SCAFFOLD_PROFILE))
SCAFFOLD_BACKUP_PROFILE := $(or $(EPHEMERAL_BACKUP),$(SCAFFOLD_BACKUP_PROFILE))
endif
COMPOSE_FILE_RESOLVER = python3 "$(SCAFFOLD_ROOT)scripts/compose_files.py" \
	--common-env-file "$(COMMON_ENV_FILE)"
DEPLOYMENT_STATE_DIR ?= $(or $(XDG_STATE_HOME),$(HOME)/.local/state)/dev-scaffold
COMPOSE_PROD_BASE = COMPOSE_PROJECT_NAME=$(PROD_COMPOSE_PROJECT) \
	PROD_ENV_FILE=$(abspath $(PROD_ENV_FILE)) docker compose --project-directory $(COMPOSE_PROJECT_DIR) \
	$(or $(shell $(COMPOSE_FILE_RESOLVER) --env-file "$(PROD_ENV_FILE)" --compose-arguments),$(error Unable to resolve production Compose files)) \
	--env-file $(PROD_ENV_FILE)
COMPOSE_PROD = $(COMPOSE_PROD_BASE) --env-file $(RELEASE_FILE)
COMPOSE_MONITOR = MONITOR_SECRETS_DIR="$(abspath deploy/secrets)" $(COMPOSE_PROD) \
	-f $(if $(MONITORING_COMPOSE_FILE),$(MONITORING_COMPOSE_FILE),deploy/docker-compose.external-monitoring.yml) --profile monitoring
COMPOSE_EPHEMERAL_BASE = COMPOSE_PROJECT_NAME=$(EPHEMERAL_COMPOSE_PROJECT) \
	PROD_ENV_FILE="$(abspath $(EPHEMERAL_ENV_FILE))" docker compose --project-directory $(COMPOSE_PROJECT_DIR) \
	$(or $(shell $(COMPOSE_FILE_RESOLVER) --env-file "$(EPHEMERAL_ENV_FILE)" --compose-arguments),$(error Unable to resolve ephemeral Compose files)) \
	--env-file "$(EPHEMERAL_ENV_FILE)"
COMPOSE_EPHEMERAL = $(COMPOSE_EPHEMERAL_BASE) --env-file $(RELEASE_FILE)
RELEASE_PULL ?= compose pull $(APPLICATION_SERVICE) $(PROD_WEB_SERVICE)$(if $(BACKUP_BUILD_COMMAND), backup)
RUN_RELEASE = compose run --rm --no-deps$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS)) $(APPLICATION_SERVICE)
MIGRATE_RELEASE = $(RUN_RELEASE) python -m app.manage migrate
# Resolve production configuration before a release manifest or its images exist.
RELEASE_CONFIG_IMAGES = RELEASE_BACKEND_IMAGE=$(RELEASE_BACKEND_TAG) RELEASE_WEB_IMAGE=$(RELEASE_WEB_TAG) \
	RELEASE_IMAGE_PREFIX=$(RELEASE_IMAGE_PREFIX) RELEASE_REVISION=$(RELEASE_REVISION) \
	$(if $(RELEASE_BACKUP_IMAGE),RELEASE_BACKUP_IMAGE="$(RELEASE_BACKUP_IMAGE)")
COMPOSE_PROD_WITHOUT_MANIFEST = $(RELEASE_CONFIG_IMAGES) $(COMPOSE_PROD_BASE)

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
COMPOSE_DEV = COMPOSE_PROJECT_NAME=$(DEV_COMPOSE_PROJECT) APP_HOST=$(APP_HOST_DEV) \
	GIT_COMMON_DIR="$(GIT_COMMON_DIR)" HOST_UID=$(HOST_UID) HOST_GID=$(HOST_GID) \
	docker compose --project-directory $(COMPOSE_PROJECT_DIR) \
	$(or $(shell $(COMPOSE_FILE_RESOLVER) --dev --env-file "$(DEV_ENV_FILE)" --compose-arguments),$(error Unable to resolve development Compose files))$(if $(DEV_COMPOSE_PROFILES), $(DEV_COMPOSE_PROFILES))$(if $(wildcard $(DEV_ENV_FILE)), --env-file "$(DEV_ENV_FILE)")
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
RELEASE_RUNTIME_FILES = $$($(COMPOSE_FILE_RESOLVER) --env-file "$(PROD_ENV_FILE)")
build: ## Build and record production images and prepare pinned runtime dependencies
	@set -e -o pipefail; \
		head="$$(git rev-parse --verify HEAD)"; \
		changes="$$(git status --porcelain=v1 --untracked-files=all)"; \
		test -z "$$changes" || { echo 'Commit changes before building a release.' >&2; exit 1; }; \
		test "$$head" = '$(RELEASE_REVISION)' || { echo 'RELEASE_REVISION must match HEAD.' >&2; exit 1; }; \
		runtime_files="$$($(COMPOSE_FILE_RESOLVER) --env-file "$(DEV_ENV_FILE)")"; \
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
			$(if $(RELEASE_PLATFORM),--platform "$(RELEASE_PLATFORM)") $$runtime_files; \
		python3 scripts/record_local_release.py --revision "$$head" \
			--profile $(SCAFFOLD_PROFILE) --prefix $(RELEASE_IMAGE_PREFIX) \
			--backend $(RELEASE_BACKEND_TAG) --web $(RELEASE_WEB_TAG) \
			$(if $(BACKUP_BUILD_COMMAND),--backup "$(RELEASE_BACKUP_IMAGE)") \
			$(if $(RELEASE_BACKEND_USER),--backend-user $(RELEASE_BACKEND_USER)) \
			$(if $(RELEASE_WEB_USER),--web-user $(RELEASE_WEB_USER)) \
			$(if $(RELEASE_PLATFORM),--platform $(RELEASE_PLATFORM)) --output $(RELEASE_FILE)

.PHONY: download download-latest
download: ## Obtain the recorded release for the exact revision without changing the checkout
	@set -e; runtime_files="$(RELEASE_RUNTIME_FILES)"; \
	python3 "$(SCAFFOLD_ROOT)scripts/download_release.py" "$(RELEASE_REVISION)" "$(SCAFFOLD_PROFILE)" \
		"$(RELEASE_FILE)" --state "$(DEPLOYMENT_STATE_DIR)" --project "$(PROJECT_NAME)" \
		--compose-project "$(PROD_COMPOSE_PROJECT)" $(if $(BACKUP_BUILD_COMMAND),--backup) $$runtime_files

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
	@trap 'status=$$?; $(MAKE) rm-ephemeral || { if [ "$$status" -eq 0 ]; then exit 1; fi; }; exit "$$status"' EXIT; \
		$(MAKE) prepare-ephemeral EXTRA_ARGS="--profile $(SCAFFOLD_PROFILE) --backup-profile $(SCAFFOLD_BACKUP_PROFILE) --host-ingress 0" && \
		$(MAKE) up-ephemeral && \
		$(MAKE) integration-test-ephemeral && \
		$(MAKE) verify-ephemeral && \
		$(MAKE) down-ephemeral && \
		$(MAKE) prepare-ephemeral EXTRA_ARGS="--profile $(SCAFFOLD_PROFILE) --backup-profile $(SCAFFOLD_BACKUP_PROFILE) --host-ingress 1" && \
		$(MAKE) up-ephemeral && \
		$(MAKE) verify-ephemeral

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
	$(if $(value COMPOSE),,@echo 'Set COMPOSE to the intended release Compose command' >&2; exit 1)
	@test -f "$(RELEASE_FILE)" || { echo 'Set RELEASE_FILE to a recorded release manifest'; exit 1; }
	set -e; compose() { $(COMPOSE) "$$@"; }; \
		compose config --quiet; \
		$(RELEASE_PULL); \
		compose up -d --no-build$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS)) db; \
		$(RUN_RELEASE) python -m app.manage check --deploy; \
		$(MIGRATE_RELEASE); \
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

.PHONY: shell-dev shell-prod shell-ephemeral monitor-check-prod monitor-check-external-prod logs-prod-monitor
shell-dev: ## Shell into the development application container
shell-prod: ## Shell into the production application container
shell-ephemeral: ## Shell into the ephemeral application container
shell-dev shell-prod shell-ephemeral: shell-%:
	$(COMPOSE) exec $(APPLICATION_SERVICE) bash

.PHONY: console-dev console-prod console-ephemeral
console-dev: ## Open the development Django console
console-prod: ## Open the production Django console
console-ephemeral: ## Open the ephemeral Django console
console-dev console-prod console-ephemeral: console-%:
	$(COMPOSE) exec $(APPLICATION_SERVICE) python -m app.manage shell

.PHONY: migrate-dev migrate-prod migrate-ephemeral
migrate-dev: ## Apply development database migrations
migrate-prod: ## Apply production database migrations
migrate-ephemeral: ## Apply ephemeral database migrations
migrate-dev: MIGRATION_MANIFEST =
migrate-prod migrate-ephemeral: MIGRATION_MANIFEST = $(RELEASE_FILE)
migrate-dev migrate-prod migrate-ephemeral: migrate-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/migrate.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$(ENV_FILE)" $(if $(MIGRATION_MANIFEST),--manifest "$(MIGRATION_MANIFEST)")

.PHONY: backup-dev backup-prod backup-ephemeral
backup-dev: ## Back up the development database
backup-prod: ## Back up the production database
backup-ephemeral: ## Back up the ephemeral database
backup-dev: BACKUP_MANIFEST =
backup-prod backup-ephemeral: BACKUP_MANIFEST = $(RELEASE_FILE)
backup-dev backup-prod backup-ephemeral: backup-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/backup.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$(ENV_FILE)" $(if $(BACKUP_MANIFEST),--manifest "$(BACKUP_MANIFEST)")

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
ENV ?= dev
%-dev: COMPOSE = $(COMPOSE_DEV)
down-prod: COMPOSE = $(COMPOSE_PROD_WITHOUT_MANIFEST)
%-prod: COMPOSE = $(COMPOSE_PROD)
down-ephemeral: COMPOSE = $(RELEASE_CONFIG_IMAGES) $(COMPOSE_EPHEMERAL_BASE)
logs-ephemeral ps-ephemeral: COMPOSE = $(COMPOSE_EPHEMERAL)

.PHONY: down-dev down-prod down-ephemeral logs-dev logs-prod logs-ephemeral ps-dev ps-prod ps-ephemeral restart-dev restart-prod wait-dev wait-prod
down-dev down-prod down-ephemeral: down-%:
	$(COMPOSE) down --remove-orphans

logs-dev logs-prod logs-ephemeral: logs-%:
	$(COMPOSE) logs -f --tail=200

ps-dev ps-prod ps-ephemeral: ps-%:
	$(COMPOSE) ps

wait-dev: ## Wait for development health
wait-prod: ## Wait for production health
.PHONY: wait-ephemeral
wait-ephemeral: ## Wait for ephemeral release health
wait-dev wait-prod wait-ephemeral: wait-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/wait_for_health.py" "$(COMMON_ENV_FILE)" "$(ENV_FILE)"

.PHONY: verify-dev verify-prod verify-ephemeral
verify-dev: ## Check development health, static delivery, and homepage
verify-dev verify-prod verify-ephemeral: verify-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/verify.py" "$(COMMON_ENV_FILE)" "$(ENV_FILE)"

verify-prod: ## Check production health, static delivery, and homepage over HTTPS
verify-ephemeral: ## Verify the running ephemeral release in its selected ingress mode

%-dev: ENV_FILE = $(DEV_ENV_FILE)
%-prod: ENV_FILE = $(PROD_ENV_FILE)
%-ephemeral: ENV_FILE = $(EPHEMERAL_ENV_FILE)
%-dev: ENV = DEV
%-prod: ENV = PROD
%-ephemeral: ENV = EPHEMERAL

restart-dev: ## Restart development services
restart-prod: .check-prod-restart ## Restart production services
restart-dev restart-prod: restart-%:
	$(MAKE) down-$*
	$(MAKE) up-$*

.PHONY: .check-prod-restart
.check-prod-restart:
	@$(call PROD_RELEASE_HISTORY,$(COMPOSE_PROD)) $(PROD_PROMOTION_FLAGS)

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
RM_DEV_ITEMS := containers volumes env sqlite legacy-backups caches
rm-dev: ## Remove selected development resources listed in CONFIRM
	@$(if $(and $(strip $(CONFIRM)),$(if $(filter-out $(RM_DEV_ITEMS),$(CONFIRM)),,yes)),true,echo 'Run make rm-dev CONFIRM="$(RM_DEV_ITEMS)" or list only the items to remove.' >&2; exit 1)
	@$(if $(and $(filter volumes,$(CONFIRM)),$(if $(filter containers,$(CONFIRM)),,yes)),echo 'Include containers in CONFIRM when removing volumes.' >&2; exit 1,true)
	@$(MAKE) check-project ENV="$(ENV)"
	@$(if $(filter containers,$(CONFIRM)),$(if $(filter volumes,$(CONFIRM)),$(RM_STATE_WRAPPER) )$(COMPOSE_DEV) --profile '*' down $(if $(filter volumes,$(CONFIRM)),-v )--remove-orphans)
	@$(if $(filter caches,$(CONFIRM)),$(RM_DEPENDENCY_CACHE))
	@$(if $(filter sqlite,$(CONFIRM)),rm -f -- backend/src/app/db.sqlite3 backend/src/app/db.sqlite3-journal backend/src/app/db.sqlite3-wal backend/src/app/db.sqlite3-shm)
	@$(if $(filter legacy-backups,$(CONFIRM)),if [ ! -L .local ]; then rm -rf -- .local/backups-dev .local/backups-dev.password .local/recovery-dev.env; fi)
	@$(if $(and $(filter env,$(CONFIRM)),$(filter $(abspath deploy/.env.dev),$(abspath $(DEV_ENV_FILE)))),rm -f -- deploy/.env.dev)

rm-dev rm-ephemeral: RM_RELEASE_RECORDS = 0
rm-prod: RM_RELEASE_RECORDS = 1
rm-dev rm-prod rm-ephemeral: RM_STATE_WRAPPER = python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" "$(DEPLOYMENT_STATE_DIR)/$(PROJECT_NAME)/$(@:rm-%=%)" --common-env-file "$(COMMON_ENV_FILE)" --env-file "$(ENV_FILE)" $(if $(filter 1,$(RM_RELEASE_RECORDS)),--remove-release-records) --remove env
rm-prod: COMPOSE = $(COMPOSE_PROD_WITHOUT_MANIFEST)
rm-prod: RM_PRECHECK = test "$(CONFIRM)" = rm-prod || { echo 'Run make rm-prod CONFIRM=rm-prod to remove production containers, volumes, and local release records.' >&2; exit 1; };
rm-prod: ## Remove production volumes and local release records; requires CONFIRM=rm-prod

rm-ephemeral: COMPOSE = $(RELEASE_CONFIG_IMAGES) $(COMPOSE_EPHEMERAL_BASE)
rm-ephemeral: RM_PRECHECK = test -f "$(EPHEMERAL_ENV_FILE)" || exit 0;
rm-ephemeral: ## Remove ephemeral services and disposable test volumes

CHECKED_PROJECT = $($(ENV)_COMPOSE_PROJECT)
OTHER_ENVIRONMENTS = $(filter-out $(ENV),PROD DEV EPHEMERAL)
OTHER_PROJECTS = $(foreach environment,$(OTHER_ENVIRONMENTS),$($(environment)_COMPOSE_PROJECT))

check-project:
	@test -n "$(CHECKED_PROJECT)" || { echo 'Select a Compose project to check.' >&2; exit 1; }
	@$(if $(filter $(CHECKED_PROJECT),$(OTHER_PROJECTS)),echo 'The Compose project must be distinct from both $(firstword $(OTHER_ENVIRONMENTS)) and $(lastword $(OTHER_ENVIRONMENTS)).' | tr '[:upper:]' '[:lower:]' >&2; exit 1,true)

rm-prod rm-ephemeral:
	@$(MAKE) check-project ENV="$(ENV)"
	@$(RM_PRECHECK) $(RM_STATE_WRAPPER) $(COMPOSE) --profile '*' down -v --remove-orphans

logs-prod: ## Follow recent production logs

.PHONY: initialize-ephemeral up-ephemeral down-ephemeral logs-ephemeral
EPHEMERAL_PROJECT_TARGETS := down-ephemeral verify-ephemeral integration-test-ephemeral
$(EPHEMERAL_PROJECT_TARGETS): check-project
%-ephemeral: COMPOSE = $(COMPOSE_EPHEMERAL)

.PHONY: verify-monitoring-config-ephemeral
verify-monitoring-config-ephemeral: ## Validate the optional monitoring Compose profile in ephemeral
verify-monitoring-config-ephemeral: verify-monitoring-config-%: prepare-%
	$(COMPOSE) $(if $(MONITORING_COMPOSE_FILE),-f $(MONITORING_COMPOSE_FILE)) --profile monitoring config --quiet

.PHONY: integration-test-ephemeral
integration-test-ephemeral: ## Check database writes and file delivery in the ephemeral release
	@python3 "$(SCAFFOLD_ROOT)scripts/integration_test.py" "$(COMMON_ENV_FILE)" "$(ENV_FILE)" \
		--compose env $(COMPOSE_EPHEMERAL_BASE)

.PHONY: .check-release-ephemeral
.check-release-ephemeral:
	@$(MAKE) check-project ENV="$(ENV)"
	@test -f "$(EPHEMERAL_ENV_FILE)" || { echo 'Run make prepare-ephemeral first.' >&2; exit 1; }
	@set -e -o pipefail; compose() { $(COMPOSE_EPHEMERAL) "$$@"; }; \
		$(call RELEASE_RUNTIME_IMAGES,compose) --validate-config "$(COMMON_ENV_FILE)" "$(EPHEMERAL_ENV_FILE)" >/dev/null

initialize-ephemeral: .check-release-ephemeral ## Initialize test data through the recorded-release workflow
	$(MAKE) initialize-release 'COMPOSE=$(COMPOSE_EPHEMERAL)' RELEASE_PULL=true

up-ephemeral: .check-release-ephemeral ## Start the recorded release with test-environment inputs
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
PROD_INPUT_CHECK = --validate-config "$(COMMON_ENV_FILE)" "$(PROD_ENV_FILE)"
PROD_RELEASE_HISTORY = set -e -o pipefail; runtime_images="$$( $(call RELEASE_RUNTIME_IMAGES,$(1)) $(PROD_INPUT_CHECK) )"; \
	python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" \
		--manifest "$(RELEASE_FILE)" \
		--common-env-file "$(COMMON_ENV_FILE)" --env-file "$(PROD_ENV_FILE)" \
		--compose-project "$(PROD_COMPOSE_PROJECT)" --runtime-images "$$runtime_images"
PROD_PROMOTION_FLAGS = --promotion-services "$(APPLICATION_SERVICE)" "$(PROD_WEB_SERVICE)" $(if $(filter immutable-backup,$(SCAFFOLD_BACKUP_PROFILE)),--backup)
# MAKE_COMMAND avoids marking the history wrapper recursive during --dry-run.
RUN_PROD_RELEASE = compose_command='$(COMPOSE_PROD)'; \
		compose() { bash -c "$$compose_command \"\$$@\"" _ "$$@"; }; \
		$(call PROD_RELEASE_HISTORY,compose) \
		$(2) --deploy "$(MAKE_COMMAND)" $(1) \
		"COMPOSE=$$compose_command" RELEASE_PULL=true

up-prod: ## Deploy the recorded production release using prepared inputs and local images
	@$(call RUN_PROD_RELEASE,deploy-release,$(PROD_PROMOTION_FLAGS))

.PHONY: up-prod-db
up-prod-db: ## Start only the prepared production database and wait for readiness
	set -e -o pipefail; compose() { $(COMPOSE_PROD) "$$@"; }; \
		$(call RELEASE_RUNTIME_IMAGES,compose) $(PROD_INPUT_CHECK) --only-service db >/dev/null; \
		compose up -d --wait --no-deps --no-build --pull never db

.PHONY: history-dev history-prod history-ephemeral
history-dev: ## List recorded development deployment and migration attempts
history-prod: ## List recorded production deployments
history-ephemeral: ## List recorded ephemeral deployment and migration attempts
history-dev history-prod history-ephemeral: history-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" --common-env-file "$(COMMON_ENV_FILE)" --env-file "$(ENV_FILE)"

.PHONY: prepare-dev prepare-prod prepare-ephemeral
prepare-dev: ## Prepare and validate private development inputs without starting services
prepare-dev: PREPARE_ENV_ARGS = --dev
prepare-dev prepare-prod: PREPARE_MODE = interactive
prepare-prod: ## Prepare and validate private production inputs without starting services
prepare-prod: EXTRA_ARGS =
prepare-ephemeral: ## Prepare isolated, non-secret release smoke-test configuration
prepare-ephemeral: PREPARE_MODE = fixture
PREPARE_EXAMPLE ?= $(SCAFFOLD_ROOT)deploy/.env.$*.example
prepare-dev prepare-prod prepare-ephemeral: prepare-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --env-file "$(ENV_FILE)" \
		--mode "$(PREPARE_MODE)" --example-env-file "$(PREPARE_EXAMPLE)" \
		--common-env-file "$(COMMON_ENV_FILE)" --project-name "$($(ENV)_COMPOSE_PROJECT)" $(PREPARE_ENV_ARGS) $(EXTRA_ARGS)

.PHONY: .dev-compose-config .prod-compose-config
.dev-compose-config: COMPOSE = $(COMPOSE_DEV)
.prod-compose-config: COMPOSE = $(COMPOSE_PROD_WITHOUT_MANIFEST)
.dev-compose-config .prod-compose-config:
	@$(COMPOSE) config --format json

.PHONY: migrations migrations-check superuser
migrations: ## Create migrations for intentional model changes
	$(DJANGO_DEV_MANAGE) makemigrations

migrations-check: ## Reject model changes without migrations
	$(call DJANGO_DEV_MANAGE,$(SOURCE_CHECK_ARGS)) makemigrations --check --dry-run

superuser: migrate-dev ## Migrate, then create an interactive Django superuser (development only)
	$(DJANGO_DEV_MANAGE) createsuperuser

ifneq ($(SCAFFOLD_BACKUP_PROFILE),none)
include $(SCAFFOLD_ROOT)profiles/$(SCAFFOLD_BACKUP_PROFILE)/profile.mk
endif

include $(SCAFFOLD_ROOT)profiles/release-transport.mk
