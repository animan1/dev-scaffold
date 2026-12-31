SCAFFOLD_ROOT := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))
COMMON_ENV_FILE := $(SCAFFOLD_ROOT)deploy/.env.common
export REMOTE_DB_BUILD_CONTEXT := $(CURDIR)
EPHEMERAL_ENV_FILE ?= $(CURDIR)/.tmp/ephemeral.env
PROD_ENV_FILE ?= deploy/.env.prod
# Capture the fixture's ingress mode before loading dev and prod settings.
SAVED_PROD_ENV_FILE := $(PROD_ENV_FILE)
COMPOSE_PROJECT_NAME :=
-include $(EPHEMERAL_ENV_FILE)
EPHEMERAL_PROJECT_INPUT := $(COMPOSE_PROJECT_NAME)
COMPOSE_PROJECT_NAME :=
PROD_ENV_FILE := $(SAVED_PROD_ENV_FILE)
include $(COMMON_ENV_FILE)
SHELL := /bin/bash
PROJECT_NAME ?= $(notdir $(CURDIR))
DIFF_BASE ?= origin/main
DEV_COMPOSE_PROJECT ?= $(PROJECT_NAME)-dev
PROD_COMPOSE_PROJECT ?= $(PROJECT_NAME)-prod
EPHEMERAL_COMPOSE_PROJECT ?= $(PROJECT_NAME)-ephemeral
override EPHEMERAL_COMPOSE_PROJECT := $(or $(EPHEMERAL_PROJECT_INPUT),$(EPHEMERAL_COMPOSE_PROJECT))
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
override DEV_COMPOSE_PROJECT := $(or $(COMPOSE_PROJECT_NAME),$(DEV_COMPOSE_PROJECT))
COMPOSE_PROJECT_NAME :=
# Save the dev host before loading production settings.
APP_HOST_DEV := $(APP_HOST)
-include $(PROD_ENV_FILE)
override PROD_COMPOSE_PROJECT := $(or $(COMPOSE_PROJECT_NAME),$(PROD_COMPOSE_PROJECT))
COMPOSE_FILE_RESOLVER = python3 "$(SCAFFOLD_ROOT)scripts/compose_files.py" \
	--common-env-file "$(COMMON_ENV_FILE)"
DEPLOYMENT_STATE_DIR ?= $(or $(XDG_STATE_HOME),$(HOME)/.local/state)/dev-scaffold
COMPOSE_PROD_BASE = COMPOSE_PROJECT_NAME=$(PROD_COMPOSE_PROJECT) \
	PROD_ENV_FILE=$(abspath $(PROD_ENV_FILE)) docker compose --project-directory $(COMPOSE_PROJECT_DIR) \
	$(or $(shell $(COMPOSE_FILE_RESOLVER) --env-file "$(PROD_ENV_FILE)" --compose-arguments),$(error Unable to resolve production Compose files)) \
	--env-file $(PROD_ENV_FILE)
COMPOSE_PROD = $(COMPOSE_PROD_BASE) --env-file $(RELEASE_FILE)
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
.PHONY: setup .setup-images
setup: .setup-images ## Prepare Docker development dependencies from committed lockfiles
.setup-images:
	$(COMPOSE_DEV) build
	$(COMPOSE_DEV) pull --ignore-buildable --policy missing

.PHONY: build-remote-db
build-remote-db: ## Build the SSH client image and print its local ID for REMOTE_DB_IMAGE
	@docker build --quiet -f deploy/remote-db/Dockerfile .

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
		"$(RELEASE_FILE)" --common-env-file "$(COMMON_ENV_FILE)" --env-file "$(PROD_ENV_FILE)" \
		$(if $(BACKUP_BUILD_COMMAND),--backup) $$runtime_files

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
	@trap 'status=$$?; $(MAKE) rm-ephemeral CONFIRM="containers volumes deployment-state backups" || { if [ "$$status" -eq 0 ]; then exit 1; fi; }; exit "$$status"' EXIT; \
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

.PHONY: rollback-dev rollback-prod rollback-ephemeral
rollback-dev: ## Restore the previous development revision and snapshot; requires CONFIRM=rollback-dev
rollback-prod: ## Restore the previous production release and snapshot; requires CONFIRM=rollback-prod
rollback-ephemeral: ## Restore the previous ephemeral release and snapshot; requires CONFIRM=rollback-ephemeral
rollback-dev rollback-prod rollback-ephemeral: rollback-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/rollback.py" "$(MAKE_COMMAND)" $* \
		--common-env-file "$(COMMON_ENV_FILE)" --env-file "$($(ENV)_ENV_FILE)" --confirm "$(if $(filter command,$(origin CONFIRM)),$(CONFIRM))" \
		$(if $(filter command environment,$(origin RELEASE_REVISION)),--revision "$(RELEASE_REVISION)") \
		$(if $(filter command environment,$(origin BACKUP_SNAPSHOT)),--snapshot "$(BACKUP_SNAPSHOT)")

.PHONY: shell-dev shell-prod shell-ephemeral monitor-check-dev monitor-check-prod monitor-check-ephemeral monitor-check-external-prod
shell-dev: ## Shell into the development application (append -<service> to select another service)
shell-prod: ## Shell into the production application (append -<service> to select another service)
shell-ephemeral: ## Shell into the ephemeral application (append -<service> to select another service)
define SHELL_COMMAND
@python3 "$(SCAFFOLD_ROOT)scripts/application_shell.py" --common-env-file "$(COMMON_ENV_FILE)" \
	--env-file "$($(ENV)_ENV_FILE)" shell
endef

shell-dev shell-prod shell-ephemeral: shell-%:
	$(SHELL_COMMAND)

.PHONY: console-dev console-prod console-ephemeral
console-dev: ## Open the development Django console
console-prod: ## Open the production Django console
console-ephemeral: ## Open the ephemeral Django console
console-dev console-prod console-ephemeral: console-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/application_shell.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" console

.PHONY: migrate-dev migrate-prod migrate-ephemeral
migrate-dev: ## Apply development database migrations
migrate-prod: ## Apply production database migrations
migrate-ephemeral: ## Apply ephemeral database migrations
migrate-dev: MIGRATION_MANIFEST =
migrate-prod migrate-ephemeral: MIGRATION_MANIFEST = $(RELEASE_FILE)
migrate-dev migrate-prod migrate-ephemeral: migrate-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/migrate.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(MIGRATION_MANIFEST),--manifest "$(MIGRATION_MANIFEST)")

.PHONY: backup-dev backup-prod backup-ephemeral backup-test-dev backup-test-prod backup-test-ephemeral
backup-dev: ## Back up the development database
backup-prod: ## Back up the production database
backup-ephemeral: ## Back up the ephemeral database
backup-dev backup-test-dev restore-dev inspect-backup-dev: BACKUP_MANIFEST =
backup-prod backup-ephemeral backup-test-prod backup-test-ephemeral restore-prod restore-ephemeral inspect-backup-prod inspect-backup-ephemeral: BACKUP_MANIFEST = $(RELEASE_FILE)
backup-dev backup-prod backup-ephemeral: backup-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/backup.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(BACKUP_MANIFEST),--manifest "$(BACKUP_MANIFEST)")

.PHONY: restore-dev restore-prod restore-ephemeral
restore-dev: ## Replace the development database from an explicit backup snapshot
restore-prod: ## Replace the production database from an explicit backup snapshot
restore-ephemeral: ## Replace the ephemeral database from an explicit backup snapshot
restore-dev restore-prod restore-ephemeral: restore-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/restore.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(BACKUP_MANIFEST),--manifest "$(BACKUP_MANIFEST)") \
		--snapshot "$(BACKUP_SNAPSHOT)" --confirm "$(CONFIRM)" $*

backup-test-dev: ## Restore the latest development backup into an isolated temporary database
backup-test-prod: ## Restore the latest production backup into an isolated temporary database
backup-test-ephemeral: ## Restore the latest ephemeral backup into an isolated temporary database
backup-test-dev backup-test-prod backup-test-ephemeral: backup-test-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/backup_test.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(BACKUP_MANIFEST),--manifest "$(BACKUP_MANIFEST)")

.PHONY: recover-dev recover-prod recover-ephemeral
recover-dev: ## Recover the newest development snapshot and its revision
recover-prod: ## Recover the newest production snapshot and its revision
recover-ephemeral: ## Recover the newest ephemeral snapshot and its revision
recover-dev recover-prod recover-ephemeral: recover-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/recover.py" "$(MAKE_COMMAND)" $* \
		--common-env-file "$(COMMON_ENV_FILE)" --env-file "$($(ENV)_ENV_FILE)" \
		--confirm "$(if $(filter command,$(origin CONFIRM)),$(CONFIRM))"

.PHONY: snapshots-dev snapshots-prod snapshots-ephemeral
snapshots-dev: ## List restorable development database snapshots
snapshots-prod: ## List restorable production database snapshots
snapshots-ephemeral: ## List restorable ephemeral database snapshots
snapshots-dev snapshots-prod snapshots-ephemeral: snapshots-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/snapshots.py" "$(MAKE_COMMAND)" \
		--common-env-file "$(COMMON_ENV_FILE)" --env-file "$($(ENV)_ENV_FILE)" \
		--select "$(SELECT)" $(if $(filter command,$(origin ENV_FILE)),--output "$(ENV_FILE)") $*

.PHONY: inspect-backup-dev inspect-backup-prod inspect-backup-ephemeral
inspect-backup-dev: ## Refresh development backup freshness from the existing repository
inspect-backup-prod: ## Refresh production backup freshness from the existing repository
inspect-backup-ephemeral: ## Refresh ephemeral backup freshness from the existing repository
inspect-backup-dev inspect-backup-prod inspect-backup-ephemeral: inspect-backup-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/inspect_backup.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(BACKUP_MANIFEST),--manifest "$(BACKUP_MANIFEST)")

monitor-check-dev: ## Run development operational checks once and report their state
monitor-check-prod: ## Run production operational checks once and report their state
monitor-check-ephemeral: ## Run ephemeral operational checks once and report their state
monitor-check-dev: MONITOR_MANIFEST =
monitor-check-prod monitor-check-ephemeral: MONITOR_MANIFEST = $(RELEASE_FILE)
monitor-check-dev monitor-check-prod monitor-check-ephemeral: monitor-check-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/monitor_check.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(MONITOR_MANIFEST),--manifest "$(MONITOR_MANIFEST)")

monitor-check-external-prod: ## Run checks once through the external monitoring profile
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV=PROD
	@python3 "$(SCAFFOLD_ROOT)scripts/external_monitor_check.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$(PROD_ENV_FILE)" --manifest "$(RELEASE_FILE)"

.PHONY: coverage coverage-backend coverage-in-container
# Keep source checks independent of the operator's database.
SOURCE_CHECK_ARGS := --no-deps --env POSTGRES_HOST= --env SQLITE_PATH=:memory:
coverage: coverage-backend ## Run tests and enforce coverage in Docker
coverage-backend:
	$(call DEV_RUN_BACKEND_MAKE,$(SOURCE_CHECK_ARGS)) \
		DIFF_BASE="$(DIFF_BASE)" coverage-in-container

coverage-in-container:
	cd "$(SCAFFOLD_ROOT)backend" && $(UV_RUN) pytest -c "$(SCAFFOLD_ROOT)$(PYTHON_PROJECT_DIR)/pyproject.toml" \
		--cov=src --cov-config=pyproject.toml --cov-report=term-missing --cov-report=xml
	cd "$(SCAFFOLD_ROOT)backend" && $(UV_RUN) diff-cover coverage.xml --config-file pyproject.toml \
		$(if $(DIFF_BASE),--compare-branch=$(DIFF_BASE))

.PHONY: check framework-check
check: ## Run source quality gates through the development toolchain
	+@python3 "$(SCAFFOLD_ROOT)scripts/record_source_check.py" "$(SCAFFOLD_PROFILE)" "$(DIFF_BASE)" "$(MAKE)" \
		format-check lint typecheck coverage migrations-check framework-check

framework-check: ## Run Django's production deployment checks
	$(COMPOSE_DEV) run --rm --no-deps \
		--env DJANGO_SETTINGS_MODULE=app.project.settings.prod \
		--env DJANGO_SECRET_KEY=check-only-abcdefghijklmnopqrstuvwxyz-0123456789-ABCDEFGHIJKLMNOPQRSTUVWXYZ \
		--env POSTGRES_HOST=db --env POSTGRES_DB=app --env POSTGRES_USER=app --env POSTGRES_PASSWORD=app \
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

ENV ?= dev

.PHONY: down-dev down-prod down-ephemeral logs-dev logs-prod logs-ephemeral ps-dev ps-prod ps-ephemeral wait-dev wait-prod
down-dev down-prod down-ephemeral: down-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/down.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)"

LOG_OPTIONS = --follow --tail 200
logs-dev-backup logs-prod-backup logs-ephemeral-backup: LOG_OPTIONS = --tail 200
logs-dev-monitor logs-prod-monitor logs-ephemeral-monitor: LOG_OPTIONS = --follow
define LOG_COMMAND
@python3 "$(SCAFFOLD_ROOT)scripts/logs.py" --common-env-file "$(COMMON_ENV_FILE)" \
	--env-file "$($(ENV)_ENV_FILE)" $(LOG_OPTIONS)
endef

logs-dev logs-prod logs-ephemeral: logs-%:
	$(LOG_COMMAND)

define PS_COMMAND
@python3 "$(SCAFFOLD_ROOT)scripts/ps.py" --common-env-file "$(COMMON_ENV_FILE)" \
	--env-file "$($(ENV)_ENV_FILE)"
endef

ps-dev ps-prod ps-ephemeral: ps-%:
	$(PS_COMMAND)

wait-dev: ## Wait for development health
wait-prod: ## Wait for production health
.PHONY: wait-ephemeral
wait-ephemeral: ## Wait for ephemeral release health
wait-dev wait-prod wait-ephemeral: wait-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/wait_for_health.py" "$(COMMON_ENV_FILE)" "$($(ENV)_ENV_FILE)"

.PHONY: verify-dev verify-prod verify-ephemeral
verify-dev: ## Check development health, static delivery, and homepage
verify-dev verify-prod verify-ephemeral: verify-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/verify.py" "$(COMMON_ENV_FILE)" "$($(ENV)_ENV_FILE)"

verify-prod: ## Check production health, static delivery, and homepage over HTTPS
verify-ephemeral: ## Verify the running ephemeral release in its selected ingress mode

%-dev: override ENV = DEV
%-prod: override ENV = PROD
%-ephemeral: override ENV = EPHEMERAL
up-dev-% .check-up-dev-% down-dev-% logs-dev-% ps-dev-% shell-dev-%: override ENV = DEV
up-prod-% .check-up-prod-% down-prod-% logs-prod-% ps-prod-% shell-prod-%: override ENV = PROD
up-ephemeral-% .check-up-ephemeral-% down-ephemeral-% logs-ephemeral-% ps-ephemeral-% shell-ephemeral-%: override ENV = EPHEMERAL

define DOWN_SERVICE
@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
@python3 "$(SCAFFOLD_ROOT)scripts/down.py" --common-env-file "$(COMMON_ENV_FILE)" \
	--env-file "$($(ENV)_ENV_FILE)" "$*"
endef

.PHONY: .force-service-target
.force-service-target:
down-dev-%: .force-service-target
	$(DOWN_SERVICE)
down-prod-%: .force-service-target
	$(DOWN_SERVICE)
down-ephemeral-%: .force-service-target
	$(DOWN_SERVICE)

logs-dev-%: .force-service-target
	$(LOG_COMMAND) "$*"
logs-prod-%: .force-service-target
	$(LOG_COMMAND) "$*"
logs-ephemeral-%: .force-service-target
	$(LOG_COMMAND) "$*"

ps-dev-%: .force-service-target
	$(PS_COMMAND) "$*"
ps-prod-%: .force-service-target
	$(PS_COMMAND) "$*"
ps-ephemeral-%: .force-service-target
	$(PS_COMMAND) "$*"

shell-dev-%: .force-service-target
	$(SHELL_COMMAND) "$*"
shell-prod-%: .force-service-target
	$(SHELL_COMMAND) "$*"
shell-ephemeral-%: .force-service-target
	$(SHELL_COMMAND) "$*"

restart-dev: ## Restart development services (append -<service> to select one)
restart-prod: ## Restart production services (append -<service> to select one)
restart-ephemeral: ## Restart ephemeral services (append -<service> to select one)
restart-%: .force-service-target
	$(MAKE) .check-up-$*
	$(MAKE) down-$*
	$(MAKE) up-$*

.PHONY: up-dev up-prod up-ephemeral .check-up-dev .check-up-prod .check-up-ephemeral down-dev logs-dev ps-dev down-prod logs-prod
up-dev: ## Start prepared development services (append -<service> to select one)
up-prod: ## Deploy the recorded production release (append -<service> to select one)
up-ephemeral: ## Start the recorded release with test inputs (append -<service> to select one)
up-dev .check-up-dev: UP_MANIFEST =
up-prod up-ephemeral .check-up-prod .check-up-ephemeral: UP_MANIFEST = $(RELEASE_FILE)
up-dev-% .check-up-dev-%: UP_MANIFEST =
up-prod-% up-ephemeral-% .check-up-prod-% .check-up-ephemeral-%: UP_MANIFEST = $(RELEASE_FILE)
up-dev up-prod up-ephemeral: up-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/up.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(UP_MANIFEST),--manifest "$(UP_MANIFEST)")
.check-up-dev .check-up-prod .check-up-ephemeral: .check-up-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/up.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(UP_MANIFEST),--manifest "$(UP_MANIFEST)") --check-only

down-dev: ## Stop development services and orphans while preserving volumes (append -<service> to stop only that service)

logs-dev: ## Follow development logs (append -<service> to select one service)

ps-dev: ## List development containers (append -<service> to select one service)
ps-prod: ## List production containers (append -<service> to select one service)
ps-ephemeral: ## List ephemeral containers (append -<service> to select one service)

down-prod: ## Stop production services while preserving volumes (append -<service> to stop only that service)

.PHONY: rm-dev rm-prod rm-ephemeral check-project
rm-dev: ## Remove selected development resources listed in CONFIRM
rm-prod: ## Remove selected production resources listed in CONFIRM
rm-ephemeral: ## Remove selected ephemeral resources listed in CONFIRM

check-project:
	@python3 "$(SCAFFOLD_ROOT)scripts/check_project.py" "$(ENV)" \
		--dev "$(DEV_ENV_FILE)" "$(DEV_COMPOSE_PROJECT)" \
		--prod "$(PROD_ENV_FILE)" "$(PROD_COMPOSE_PROJECT)" \
		--ephemeral "$(EPHEMERAL_ENV_FILE)" "$(EPHEMERAL_COMPOSE_PROJECT)"

rm-dev rm-prod rm-ephemeral: rm-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/rm.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" --prod-env-file "$(PROD_ENV_FILE)" --confirm "$(CONFIRM)" $*

logs-prod: ## Follow production logs (append -<service> to select one service)

.PHONY: down-ephemeral logs-ephemeral
verify-ephemeral: check-project
.PHONY: config-dev config-prod config-ephemeral
config-dev: ## Write the resolved development Compose configuration
config-prod: ## Write the resolved production Compose configuration
config-ephemeral: ## Write the resolved ephemeral Compose configuration
config-dev: CONFIG_MANIFEST =
config-prod config-ephemeral: CONFIG_MANIFEST = $(RELEASE_FILE)
config-dev config-prod config-ephemeral: config-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/config.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" $(if $(CONFIG_MANIFEST),--manifest "$(CONFIG_MANIFEST)") $*

.PHONY: integration-test-dev integration-test-ephemeral
integration-test-dev: ## Check database writes and reads in the development application
integration-test-ephemeral: ## Check database writes and file delivery in the ephemeral release
integration-test-dev integration-test-ephemeral: integration-test-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/integration_test.py" "$(COMMON_ENV_FILE)" "$($(ENV)_ENV_FILE)"

down-ephemeral: ## Stop ephemeral services while preserving test volumes (append -<service> to stop only that service)

logs-ephemeral: ## Follow ephemeral logs (append -<service> to select one service)

up-dev-db: ## Start only the prepared development database and wait for readiness
up-prod-db: ## Start only the prepared production database and wait for readiness
up-ephemeral-db: ## Start only the prepared ephemeral database and wait for readiness
up-dev-backup: ## Start only the prepared development backup worker
up-prod-backup: ## Start only the prepared production backup worker
up-ephemeral-backup: ## Start only the prepared ephemeral backup worker

define UP_SERVICE
@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
@python3 "$(SCAFFOLD_ROOT)scripts/up_service.py" --common-env-file "$(COMMON_ENV_FILE)" \
	--env-file "$($(ENV)_ENV_FILE)" $(if $(UP_MANIFEST),--manifest "$(UP_MANIFEST)") "$*"
endef

up-dev-%: .force-service-target
	$(UP_SERVICE)
up-prod-%: .force-service-target
	$(UP_SERVICE)
up-ephemeral-%: .force-service-target
	$(UP_SERVICE)

.check-up-dev-%: .force-service-target
	$(UP_SERVICE) --check-only
.check-up-prod-%: .force-service-target
	$(UP_SERVICE) --check-only
.check-up-ephemeral-%: .force-service-target
	$(UP_SERVICE) --check-only

.PHONY: history-dev history-prod history-ephemeral
history-dev: ## List recorded development deployment and migration attempts
history-prod: ## List recorded production deployments
history-ephemeral: ## List recorded ephemeral deployment and migration attempts
history-dev history-prod history-ephemeral: history-%:
	@python3 "$(SCAFFOLD_ROOT)scripts/deployment_history.py" --common-env-file "$(COMMON_ENV_FILE)" --env-file "$($(ENV)_ENV_FILE)"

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
	@python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --env-file "$($(ENV)_ENV_FILE)" \
		--mode "$(PREPARE_MODE)" --example-env-file "$(PREPARE_EXAMPLE)" \
		--common-env-file "$(COMMON_ENV_FILE)" --project-name "$($(ENV)_COMPOSE_PROJECT)" $(PREPARE_ENV_ARGS) $(EXTRA_ARGS)

.PHONY: .dev-compose-config .prod-compose-config
.dev-compose-config: COMPOSE = $(COMPOSE_DEV)
.prod-compose-config: COMPOSE = $(COMPOSE_PROD_WITHOUT_MANIFEST)
.dev-compose-config .prod-compose-config:
	@$(COMPOSE) config --format json

.PHONY: migrations migrations-check superuser-dev superuser-prod superuser-ephemeral
migrations: ## Create migrations for intentional model changes
	$(DJANGO_DEV_MANAGE) makemigrations

migrations-check: ## Reject model changes without migrations
	$(call DJANGO_DEV_MANAGE,$(SOURCE_CHECK_ARGS)) makemigrations --check --dry-run

superuser-dev: ## Create an administrative account in the running development application
superuser-prod: ## Create an administrative account in the running production application
superuser-ephemeral: ## Create an administrative account in the running ephemeral application
superuser-dev superuser-prod superuser-ephemeral: superuser-%:
	@$(MAKE) -f "$(SCAFFOLD_ROOT)Makefile" check-project ENV="$(ENV)"
	@python3 "$(SCAFFOLD_ROOT)scripts/application_shell.py" --common-env-file "$(COMMON_ENV_FILE)" \
		--env-file "$($(ENV)_ENV_FILE)" superuser

ifneq ($(SCAFFOLD_BACKUP_PROFILE),none)
include $(SCAFFOLD_ROOT)profiles/$(SCAFFOLD_BACKUP_PROFILE)/profile.mk
endif

include $(SCAFFOLD_ROOT)profiles/release-transport.mk
