PROJECT_NAME ?= $(notdir $(CURDIR))
BACKUP_POSTGRES_SOURCE ?= postgres:16.10-bookworm
BACKUP_RESTIC_SOURCE ?= restic/restic:0.19.1
BACKUP_RCLONE_SOURCE ?= rclone/rclone:1.74.4
BACKUP_POSTGRES_IMAGE ?= $(BACKUP_POSTGRES_SOURCE)@sha256:38471f330eb885e04de130b768d6db4e10469e2311879c7e5c699f6d2d8a1c74
BACKUP_RESTIC_IMAGE ?= $(BACKUP_RESTIC_SOURCE)@sha256:136600b6ff6843d61d355f7f71f460a166429f35de6fd11b568fece3c9a4d510
BACKUP_RCLONE_IMAGE ?= $(BACKUP_RCLONE_SOURCE)@sha256:c61954aaa32328a5486715dd063a81c7879f5195ad3505cd362deddd509dc4a1
RELEASE_BACKUP_IMAGE ?= local/$(PROJECT_NAME)-backup:$(shell git -C $(SCAFFOLD_ROOT) rev-parse HEAD)
BACKUP_DOCKERFILE := profiles/immutable-backup/Dockerfile
DEPENDENCY_IMAGE_FILES += $(BACKUP_DOCKERFILE) profiles/immutable-backup/profile.mk
BACKUP_COMPOSE_FILE := profiles/immutable-backup/compose.yml
BACKUP_PUBLICATION_FILES = $(BACKUP_COMPOSE_FILE) profiles/immutable-backup/publication.compose.yml
BACKUP_RELEASE_FILES = $(BACKUP_PUBLICATION_FILES) profiles/immutable-backup/monitor.compose.yml
BACKUP_EXERCISE_COMPOSE_FILE := profiles/immutable-backup/exercise.compose.yml
BACKUP_EXERCISE_ROOT ?= $(CURDIR)/.tmp/immutable-backup-exercise
BACKUP_EXERCISE_PROJECT ?= $(PROJECT_NAME)-backup-exercise
BACKUP_COMPOSE_CONTRACT_PROJECT ?= $(PROJECT_NAME)-backup-contract
BACKUP_COMPOSE_CONTRACT_ENV_FILE ?= $(CURDIR)/.tmp/immutable-backup-compose.env
BACKUP_DATABASE_SERVICE ?= db
export BACKUP_DATABASE_BACKEND ?= postgresql
export BACKUP_PUBLICATION_REPOSITORY ?= /publication
BACKUP_SERVICE ?= backup
BACKUP_SNAPSHOT ?= latest
BACKUP_RESTORE_CONFIRM_VALUE := restore-production-database

COMPOSE_FILES_PROD += $(BACKUP_RELEASE_FILES)
COMPOSE_FILES_EPHEMERAL += $(BACKUP_RELEASE_FILES)
BACKUP_ENABLED_PROD := 1
ifeq ($(SCAFFOLD_PROFILE),react-vite)
BACKUP_COMPOSE_CONTRACT_FILES = deploy/docker-compose.prod.yml $(BACKUP_RELEASE_FILES)
BACKUP_COMPOSE_CONTRACT_PROJECT_DIRECTORY =
BACKUP_WRITER_SERVICES ?= backend monitor backup
else ifeq ($(SCAFFOLD_PROFILE),server-rendered-django)
BACKUP_COMPOSE_CONTRACT_FILES = $(RELEASE_COMPOSE_FILE) $(BACKUP_RELEASE_FILES)
BACKUP_COMPOSE_CONTRACT_PROJECT_DIRECTORY = --project-directory .
BACKUP_WRITER_SERVICES ?= app monitor backup
else
$(error The immutable-backup profile needs a production Compose contract for SCAFFOLD_PROFILE=$(SCAFFOLD_PROFILE))
endif

BACKUP_COMPOSE_CONTRACT = COMPOSE_PROJECT_NAME=$(BACKUP_COMPOSE_CONTRACT_PROJECT) \
	PROD_ENV_FILE=$(BACKUP_COMPOSE_CONTRACT_ENV_FILE) \
	BACKUP_LOCAL_PATH=$(BACKUP_EXERCISE_ROOT)/repository \
	BACKUP_PUBLICATION_PATH=$(BACKUP_EXERCISE_ROOT)/publication \
	BACKUP_RUNTIME_GID=$(shell id -g) \
	RELEASE_BACKEND_IMAGE=local/backup-contract-backend:test \
	RELEASE_WEB_IMAGE=local/backup-contract-web:test \
	RELEASE_BACKUP_IMAGE=local/backup-contract:test \
	docker compose $(BACKUP_COMPOSE_CONTRACT_PROJECT_DIRECTORY) \
	$(addprefix -f ,$(BACKUP_COMPOSE_CONTRACT_FILES)) --env-file $(BACKUP_COMPOSE_CONTRACT_ENV_FILE) \
	--profile monitoring

BACKUP_RUN = run --rm --no-deps$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS)) \
	$(if $(BACKUP_RELEASE_TAGS),$(BACKUP_RELEASE_TAGS) )$(if $(BACKUP_ROLLBACK_TAG),-e BACKUP_ROLLBACK_TAG -e BACKUP_PREVIOUS_ROLLBACK_TAG )$(BACKUP_SERVICE)
BACKUP_EXERCISE_COMPOSE = COMPOSE_PROJECT_NAME=$(BACKUP_EXERCISE_PROJECT) \
	RELEASE_BACKUP_IMAGE=$(RELEASE_BACKUP_IMAGE) BACKUP_LOCAL_PATH=$(BACKUP_EXERCISE_ROOT)/repository \
	BACKUP_PUBLICATION_PATH=$(BACKUP_EXERCISE_ROOT)/publication \
	BACKUP_RUNTIME_GID=$(shell id -g) \
	BACKUP_POSTGRES_IMAGE=$(BACKUP_POSTGRES_IMAGE) BACKUP_REPOSITORY=/backups \
	BACKUP_PASSWORD=exercise-only POSTGRES_DB=backup_exercise \
	POSTGRES_USER=backup_exercise POSTGRES_PASSWORD=exercise-only \
	docker compose --project-directory . $(addprefix -f ,$(BACKUP_PUBLICATION_FILES)) \
	-f $(BACKUP_EXERCISE_COMPOSE_FILE)
BACKUP_EXERCISE_RUN = $(BACKUP_EXERCISE_COMPOSE) run --rm --no-deps $(BACKUP_SERVICE)

.PHONY: backup-images-pull
backup-images-pull: ## Pull the versioned backup component images used for dependency review
	docker pull $(BACKUP_POSTGRES_SOURCE)
	docker pull $(BACKUP_RESTIC_SOURCE)
	docker pull $(BACKUP_RCLONE_SOURCE)

.PHONY: backup-images-digests
backup-images-digests: backup-images-pull ## Print candidate immutable backup component digests
	docker image inspect $(BACKUP_POSTGRES_SOURCE) $(BACKUP_RESTIC_SOURCE) \
		$(BACKUP_RCLONE_SOURCE) --format '{{index .RepoDigests 0}}'

BACKUP_BUILD_COMMAND = docker build -f $(if $(BACKUP_BUILD_CONTEXT),"$(BACKUP_BUILD_CONTEXT)"/)$(BACKUP_DOCKERFILE) \
		--build-arg POSTGRES_IMAGE=$(BACKUP_POSTGRES_IMAGE) \
		--build-arg RESTIC_IMAGE=$(BACKUP_RESTIC_IMAGE) \
		--build-arg RCLONE_IMAGE=$(BACKUP_RCLONE_IMAGE) \
		$(if $(RELEASE_PLATFORM),--platform $(RELEASE_PLATFORM)) -t $(RELEASE_BACKUP_IMAGE) \
		$(if $(BACKUP_BUILD_REVISION),--label org.opencontainers.image.revision="$(BACKUP_BUILD_REVISION)" )$(if $(BACKUP_BUILD_CONTEXT),"$(BACKUP_BUILD_CONTEXT)",.)

.PHONY: build-backup-image
build-backup-image: ## Build the profile-owned backup tool image from immutable inputs
	$(BACKUP_BUILD_COMMAND)

.PHONY: verify-backup-image
verify-backup-image: build-backup-image ## Verify the exact backup image tool and user contract
	@test "$$(docker image inspect --format='{{.Config.User}}' $(RELEASE_BACKUP_IMAGE))" = "scaffold-backup"
	docker run --rm --entrypoint sh $(RELEASE_BACKUP_IMAGE) -c \
		'pg_dump --version | grep -q "16.10" \
		&& restic version | grep -q "restic 0.19.1" \
		&& rclone version | grep -q "rclone v1.74.4" \
		&& jq --version \
		&& test -x /usr/local/bin/scaffold-backup \
		&& test -s /etc/ssl/certs/ca-certificates.crt'
	docker run --rm --user 0:0 --entrypoint bash \
		-v "$(SCAFFOLD_ROOT)profiles/immutable-backup/verify-image.sh:/tmp/verify-image.sh:ro" \
		-e POSTGRES_USER=check -e POSTGRES_DB=check -e POSTGRES_PASSWORD=check \
		-e BACKUP_PUBLICATION_REPOSITORY=/publication \
		-e RESTIC_PASSWORD=check -e RESTIC_REPOSITORY=/backups $(RELEASE_BACKUP_IMAGE) -ec \
		'bash /tmp/verify-image.sh'

.PHONY: prepare-backup-compose-contract
prepare-backup-compose-contract:
	@mkdir -p $(dir $(BACKUP_COMPOSE_CONTRACT_ENV_FILE))
	@printf '%s\n' \
		'DJANGO_SECRET_KEY=backup-compose-contract-only' \
		'POSTGRES_DB=app' \
		'POSTGRES_PASSWORD=backup-compose-contract-only' \
		'POSTGRES_USER=app' \
		> $(BACKUP_COMPOSE_CONTRACT_ENV_FILE)

.PHONY: verify-backup-compose
verify-backup-compose: build-backup-image prepare-backup-compose-contract ## Validate the resolved backup worker and monitor contract
	@$(BACKUP_COMPOSE_CONTRACT) config --format json \
		| docker run --rm -i --entrypoint jq $(RELEASE_BACKUP_IMAGE) -e \
		--arg project '$(BACKUP_COMPOSE_CONTRACT_PROJECT)' \
		'(.services.backup.volumes | map(select(.target == "/backup-status")) | first.source) as $$status | ($$status != null) and (.services.monitor.environment.BACKUP_STATUS_DIR == "/backup-status") and any(.services.monitor.volumes[]; .source == $$status and .target == "/backup-status" and .read_only == true) and (.volumes[$$status].name == ($$project + "_backup_status"))' >/dev/null
	$(BACKUP_EXERCISE_COMPOSE) config --quiet

.PHONY: prepare-backup-exercise
prepare-backup-exercise: build-backup-image
	@install -d -g $(shell id -g) -m 2770 $(BACKUP_EXERCISE_ROOT)/repository $(BACKUP_EXERCISE_ROOT)/publication
	$(BACKUP_EXERCISE_COMPOSE) down -v --remove-orphans
	$(BACKUP_EXERCISE_COMPOSE) run --rm --no-deps backup-init
	$(BACKUP_EXERCISE_COMPOSE) run --rm --no-deps --user 0:0 \
		--entrypoint sh $(BACKUP_SERVICE) -c 'find /backups -mindepth 1 -delete'
	$(BACKUP_EXERCISE_COMPOSE) up -d --wait $(BACKUP_DATABASE_SERVICE)

.PHONY: exercise-backup-profile
exercise-backup-profile: prepare-backup-exercise ## Run real backup and isolated restore verification against disposable PostgreSQL
	$(BACKUP_EXERCISE_RUN) once
	$(BACKUP_EXERCISE_RUN) verify
	$(BACKUP_EXERCISE_RUN) snapshots
	$(BACKUP_EXERCISE_COMPOSE) run --rm --no-deps --entrypoint sh \
		$(BACKUP_SERVICE) -c 'test -s /backup-status/last-backup \
		&& test -s /backup-status/last-restore-verification \
		&& test "$$(PGPASSWORD="$${POSTGRES_PASSWORD}" psql \
			--host db --username backup_exercise \
			--dbname backup_exercise --tuples-only --no-align \
			--command "SELECT count(*) FROM pg_database \
			WHERE datname LIKE '\''backup_restore_verify_%'\''")" = 0'
	$(MAKE) down-backup-exercise

.PHONY: logs-backup-exercise
logs-backup-exercise: ## Show disposable backup exercise logs
	$(BACKUP_EXERCISE_COMPOSE) logs --tail=200

.PHONY: down-backup-exercise
down-backup-exercise: ## Remove only the disposable backup exercise data
	$(BACKUP_EXERCISE_COMPOSE) run --rm --no-deps --user 0:0 \
		--entrypoint sh $(BACKUP_SERVICE) -c 'find /backups -mindepth 1 -delete'
	$(BACKUP_EXERCISE_COMPOSE) down -v --remove-orphans

.PHONY: backup-image-versions
backup-image-versions: build-backup-image ## Print the exact tools installed in the backup image
	docker run --rm --entrypoint sh $(RELEASE_BACKUP_IMAGE) -c \
		'pg_dump --version; restic version; rclone version'

BACKUP_OPERATIONS := backup-test inspect-backup snapshots restore
backup-database-ready-prod backup-storage-ready-prod backup-prod $(addsuffix -prod,$(BACKUP_OPERATIONS)): SELECTED_ENV = PROD
backup-database-ready-prod backup-storage-ready-prod backup-prod $(addsuffix -prod,$(BACKUP_OPERATIONS)): COMPOSE_MODE = release
backup-database-ready-dev backup-storage-ready-dev backup-dev up-dev .build-backup-image-dev $(addsuffix -dev,$(BACKUP_OPERATIONS)): SELECTED_ENV = DEV

ifneq ($(filter backup,$(COMPOSE_PROFILES_DEV)),)
BACKUP_ENABLED_DEV := 1
COMPOSE_FILES_DEV += $(BACKUP_PUBLICATION_FILES) profiles/immutable-backup/development.compose.yml
setup: .build-backup-image-dev
up-dev $(addsuffix -dev,$(BACKUP_OPERATIONS)): BACKUP_IMAGE_CHECK = docker image inspect local/$(COMPOSE_PROJECT_$(SELECTED_ENV))-backup:dev >/dev/null 2>&1 || \
	{ echo 'Development backup image missing. Run make setup before make up-dev.' >&2; exit 1; }; \
		python3 "$(SCAFFOLD_ROOT)scripts/validate_prod_config.py" --dev --env-file "$(ENV_FILE_DEV)"
endif
rm-dev: COMPOSE_FILES_DEV := $(filter-out profiles/immutable-backup/publication.compose.yml,$(COMPOSE_FILES_DEV))
rm-prod: COMPOSE_FILES_PROD := $(filter-out profiles/immutable-backup/publication.compose.yml,$(COMPOSE_FILES_PROD))
.PHONY: .build-backup-image-dev
.build-backup-image-dev: RELEASE_BACKUP_IMAGE = local/$(COMPOSE_PROJECT_$(SELECTED_ENV))-backup:dev
.build-backup-image-dev: build-backup-image
backup-dev: BACKUP_RELEASE_TAGS = -e BACKUP_RELEASE_REVISION="$(shell git rev-parse HEAD)" -e BACKUP_BACKEND_IMAGE="$$image"
backup-dev: ## Back up the running development database

.PHONY: .check-backups-enabled
.backup-storage-ready-dev: .check-backups-enabled
.check-backups-enabled:
	@test -n "$(filter backup,$(COMPOSE_PROFILES_DEV))" || \
		{ echo 'Set COMPOSE_PROFILES_DEV=backup in $(ENV_FILE_DEV) to enable development backups.' >&2; exit 1; }

.PHONY: backup-database-ready-dev backup-database-ready-prod backup-storage-ready-dev backup-storage-ready-prod backup-dev backup-prod
backup-database-ready-dev backup-database-ready-prod: backup-database-ready-%: .backup-database-ready-%
.backup-database-ready-%: .force
	$(COMPOSE) up -d --wait$(if $(RELEASE_START_FLAGS), --no-build $(RELEASE_START_FLAGS)) $(BACKUP_DATABASE_SERVICE)

backup-storage-ready-dev backup-storage-ready-prod: backup-storage-ready-%: .backup-storage-ready-%
.backup-storage-ready-%: prepare-%
	$(COMPOSE) run --rm --no-deps$(if $(RELEASE_START_FLAGS), $(RELEASE_START_FLAGS)) backup-init

backup-prod: ## Create, retain, prune, and integrity-check an encrypted database backup
backup-dev backup-prod: backup-%: .backup-%
.backup-%: prepare-%
	$(MAKE) -o prepare-$* backup-storage-ready-$*
	$(MAKE) backup-database-ready-$*
	@set -e; \
		$(if $(BACKUP_RELEASE_TAGS),container="$$( $(COMPOSE) ps -q $(APPLICATION_SERVICE) )"; \
		image="$$(docker container inspect --format '{{.Image}}' "$$container")";) \
		$(COMPOSE) $(BACKUP_RUN) once

.PHONY: $(addsuffix -dev,$(BACKUP_OPERATIONS)) $(addsuffix -prod,$(BACKUP_OPERATIONS))
$(addsuffix -prod,$(BACKUP_OPERATIONS)): BACKUP_IMAGE_CHECK = set -o pipefail; $(RELEASE_RUNTIME_IMAGES) --only-service backup >/dev/null
.backup-operation-test-dev .backup-operation-inspect-dev .backup-operation-snapshots-dev .restore-dev: .check-backups-enabled
$(addsuffix -dev,$(BACKUP_OPERATIONS)) $(addsuffix -prod,$(BACKUP_OPERATIONS)): RELEASE_START_FLAGS = --pull never

backup-test-dev: ## Restore the latest dev backup into an isolated temporary database
backup-test-prod: ## Restore the latest prod backup into an isolated temporary database
inspect-backup-dev: ## Refresh dev backup freshness from the existing repository
inspect-backup-prod: ## Refresh prod backup freshness from the existing repository
snapshots-dev: ## List snapshots in the development working repository
snapshots-prod: ## List snapshots in the production working repository
backup-test-dev backup-test-prod: BACKUP_ACTION = verify
inspect-backup-dev inspect-backup-prod: BACKUP_ACTION = inspect
snapshots-dev snapshots-prod: BACKUP_ACTION = snapshots
BACKUP_ENV = $(lastword $(subst -, ,$@))
backup-test-dev backup-test-prod: backup-test-%: .backup-operation-test-%
inspect-backup-dev inspect-backup-prod: inspect-backup-%: .backup-operation-inspect-%
snapshots-dev snapshots-prod: snapshots-%: .backup-operation-snapshots-%
.backup-operation-%: .force
	@$(BACKUP_IMAGE_CHECK)
	$(MAKE) backup-storage-ready-$(BACKUP_ENV) RELEASE_START_FLAGS="$(RELEASE_START_FLAGS)"
	$(if $(filter verify,$(BACKUP_ACTION)),$(MAKE) backup-database-ready-$(BACKUP_ENV) RELEASE_START_FLAGS="$(RELEASE_START_FLAGS)")
	$(COMPOSE) $(BACKUP_RUN) $(BACKUP_ACTION)

.PHONY: up-prod-backup down-prod-backup
up-prod-backup down-prod-backup logs-prod-backup .check-rollback-snapshot: SELECTED_ENV = PROD
up-prod-backup down-prod-backup logs-prod-backup .check-rollback-snapshot: COMPOSE_MODE = release
up-prod-backup: .start-backup-worker ## Start only the backup worker using the recorded release
.PHONY: .start-backup-worker
.start-backup-worker:
	@set -o pipefail; $(RELEASE_RUNTIME_IMAGES) --only-service backup >/dev/null
	@set -e; \
		db="$$( $(COMPOSE) ps -q $(BACKUP_DATABASE_SERVICE) )"; \
		init="$$( $(COMPOSE) ps --all -q backup-init )"; \
		test -n "$$db" && test "$$(docker container inspect --format '{{.State.Health.Status}}' "$$db")" = healthy || \
			{ echo 'Start the production database and wait for it to be healthy before starting the backup worker.' >&2; exit 1; }; \
		test -n "$$init" && test "$$(docker container inspect --format '{{.State.Status}}:{{.State.ExitCode}}' "$$init")" = exited:0 || \
			{ echo 'Run the full production startup to initialize backup storage before starting the backup worker.' >&2; exit 1; }
	$(COMPOSE) up -d --wait --no-deps --no-build --pull never backup

down-prod-backup: .stop-backup-worker ## Stop only the backup worker
.PHONY: .stop-backup-worker
.stop-backup-worker:
	$(COMPOSE) stop backup

.PHONY: logs-prod-backup
logs-prod-backup: .backup-worker-logs ## Show recent scheduled backup worker logs
.PHONY: .backup-worker-logs
.backup-worker-logs:
	$(COMPOSE) logs --tail=200 $(BACKUP_SERVICE)

.PHONY: .check-rollback-snapshot
.check-rollback-snapshot:
	$(COMPOSE) run --rm --no-deps --pull never --entrypoint sh \
		-e BACKUP_RESTORE_SNAPSHOT=$(BACKUP_SNAPSHOT) $(BACKUP_SERVICE) -ec \
		'restic snapshots --no-lock --json --host "$$BACKUP_HOST" --tag "$$BACKUP_TAG" \
		--tag "$$BACKUP_TAG-rollback" | jq -e --arg id "$$BACKUP_RESTORE_SNAPSHOT" \
		"any(.[]; .id == \$$id)" >/dev/null'

restore-prod: ## Replace the configured database from BACKUP_SNAPSHOT; requires CONFIRM=restore-prod
restore-dev: ## Replace the configured database from BACKUP_SNAPSHOT; requires CONFIRM=restore-dev
restore-dev: BACKUP_WRITER_SERVICES = $(APPLICATION_SERVICE) $(BACKUP_SERVICE)
restore-dev: CHECKED_ENV = DEV
restore-prod: CHECKED_ENV = PROD
restore-dev restore-prod: restore-%: .restore-%
.restore-%: .force
	@if [[ "$(CONFIRM)" != "restore-$*" ]]; then \
		echo "Refusing to replace the configured database."; \
		echo "Run: make restore-$* CONFIRM=restore-$* BACKUP_SNAPSHOT=$(BACKUP_SNAPSHOT)"; \
		exit 1; \
	fi
	$(MAKE) check-project CHECKED_ENV="$(CHECKED_ENV)"
	@$(BACKUP_IMAGE_CHECK)
	$(MAKE) backup-storage-ready-$(BACKUP_ENV) RELEASE_START_FLAGS="$(RELEASE_START_FLAGS)"
	$(COMPOSE) stop $(BACKUP_WRITER_SERVICES)
	$(MAKE) backup-database-ready-$(BACKUP_ENV) RELEASE_START_FLAGS="$(RELEASE_START_FLAGS)"
	$(COMPOSE) run --rm --no-deps $(RELEASE_START_FLAGS) \
		-e BACKUP_RESTORE_CONFIRMATION=$(BACKUP_RESTORE_CONFIRM_VALUE) \
		-e BACKUP_RESTORE_SNAPSHOT=$(BACKUP_SNAPSHOT) $(BACKUP_SERVICE) restore
	@echo "Database restore complete; run the consuming project's migration, startup, and smoke procedures."
