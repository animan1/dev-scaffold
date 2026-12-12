DEV_COMPOSE_FILE := deploy/docker-compose.dev.yml
ifneq ($(or $(findstring postgres://,$(DEV_DATABASE_URL)),$(findstring postgresql://,$(DEV_DATABASE_URL))),)
ifneq ($(or $(findstring @db:,$(DEV_DATABASE_URL)),$(findstring @db/,$(DEV_DATABASE_URL))),)
DEV_COMPOSE_FILES += -f deploy/docker-compose.dev-postgres.yml
endif
endif
COMPOSE_PROJECT_DIR := deploy
APPLICATION_SERVICE := backend
CONTAINER_PYTHON_PROJECT_DIR := /app
FRONTEND_DIR := frontend
RELEASE_BACKEND_CONTEXT := backend
RELEASE_BACKEND_DOCKERFILE := backend/Dockerfile
RELEASE_WEB_DOCKERFILE := deploy/nginx/Dockerfile
DEPENDENCY_IMAGE_FILES := backend/Dockerfile deploy/nginx/Dockerfile \
	deploy/docker-compose.dev.yml deploy/docker-compose.prod.yml
MONITORING ?= 0
MONITORING_COMPOSE_FILE := deploy/docker-compose.external-monitoring.yml
RELEASE_COMPOSE_FILES := -f deploy/docker-compose.prod.yml -f deploy/docker-compose.release.yml
PROD_COMPOSE_FILES := $(RELEASE_COMPOSE_FILES)
EPHEMERAL_COMPOSE_FILES = $(RELEASE_COMPOSE_FILES) \
	-f $(if $(filter 1,$(HOST_INGRESS)),deploy/docker-compose.host-ingress.yml,deploy/docker-compose.ephemeral.yml)
PROD_COMPOSE_PROFILES :=
ifeq ($(HOST_INGRESS),1)
PROD_COMPOSE_FILES += -f deploy/docker-compose.host-ingress.yml
endif
ifeq ($(MONITORING),1)
PROD_COMPOSE_FILES += -f $(MONITORING_COMPOSE_FILE)
PROD_COMPOSE_PROFILES += --profile monitoring
endif
PROD_WEB_SERVICE := nginx

# ---- Paths ----
PYTHON_PROJECT_DIR := backend
SMOKE_HOME_PATTERN := dev-scaffold\|id="root"

# ---- Frontend (Vite/React/TS) ----
FRONTEND_WRITE_ENV = --user "$(HOST_UID):$(HOST_GID)" --env HOME=/tmp --env COREPACK_HOME=/tmp/corepack
# List backend prerequisites first to preserve serial execution order.
.PHONY: setup-frontend setup-frontend-in-container
setup: setup-backend setup-frontend
setup-frontend: ## Install locked frontend dependencies in Docker
	@mkdir -p "$(FRONTEND_DIR)/node_modules"
	$(COMPOSE_DEV) run --rm --no-deps $(FRONTEND_WRITE_ENV) \
		--volume "$(abspath $(FRONTEND_DIR))/node_modules:/app/node_modules" \
		frontend make -f /workspace/Makefile SCAFFOLD_PROFILE=react-vite setup-frontend-in-container

setup-frontend-in-container:
	corepack pnpm install --frozen-lockfile

rm-dev: RM_DEPENDENCY_CACHE = dependencies="$(abspath $(FRONTEND_DIR))/node_modules"; \
	coverage="$(abspath $(FRONTEND_DIR))/coverage"; \
	rm -rf -- "$$dependencies" "$$coverage" || (set -x; sudo -- rm -rf -- "$$dependencies" "$$coverage")

.PHONY: run-dev-frontend
run-dev-frontend: ## Run Vite dev server
	cd $(FRONTEND_DIR) && pnpm dev

.PHONY: build-frontend
build-frontend: ## Build frontend (Vite)
	cd $(FRONTEND_DIR) && pnpm build

.PHONY: lint-frontend
precommit: precommit-backend lint-frontend format-check-frontend
lint: lint-backend lint-frontend
lint-frontend: ## ESLint (frontend)
	$(COMPOSE_DEV) run --rm --no-deps \
		--volume "$(abspath $(FRONTEND_DIR))/node_modules:/app/node_modules" \
		frontend corepack pnpm lint --max-warnings 0

.PHONY: format-frontend
format-frontend: ## Prettier write (frontend)
	cd $(FRONTEND_DIR) && pnpm format

.PHONY: format-check-frontend
format-check: format-check-backend format-check-frontend
format-check-frontend: ## Prettier check (frontend)
	$(COMPOSE_DEV) run --rm --no-deps \
		--volume "$(abspath $(FRONTEND_DIR))/node_modules:/app/node_modules" \
		frontend corepack pnpm fmt-check

.PHONY: test-frontend test-frontend-in-container
test: test-backend test-frontend
test-in-container: test-backend-in-container test-frontend-in-container
test-frontend: ## Run frontend tests in Docker
	$(COMPOSE_DEV) run --rm --no-deps frontend sh -ec 'corepack pnpm install --frozen-lockfile && \
		make --no-print-directory -f /workspace/Makefile SCAFFOLD_PROFILE=react-vite \
		FRONTEND_DIR=/app COVERAGE=$(COVERAGE) test-frontend-in-container'

FE_COVERAGE_ARGS :=
ifeq ($(COVERAGE),1)
FE_COVERAGE_ARGS := --coverage
endif
test-frontend-in-container:
	cd $(FRONTEND_DIR) && corepack pnpm run test $(FE_COVERAGE_ARGS)

.PHONY: typecheck-frontend
typecheck: typecheck-backend typecheck-frontend
typecheck-frontend: ## TypeScript typecheck (frontend)
	$(COMPOSE_DEV) run --rm --no-deps \
		--volume "$(abspath $(FRONTEND_DIR))/node_modules:/app/node_modules" \
		frontend corepack pnpm typecheck

.PHONY: coverage-frontend
coverage: coverage-backend coverage-frontend
coverage-frontend:
	$(COMPOSE_DEV) run --rm --no-deps $(FRONTEND_WRITE_ENV) --workdir /workspace/frontend \
		frontend make --no-print-directory -f /workspace/Makefile SCAFFOLD_PROFILE=react-vite \
		FRONTEND_DIR=/workspace/frontend COVERAGE=1 setup-frontend-in-container test-frontend-in-container
	$(COMPOSE_DEV) run --rm --no-deps --workdir /workspace/frontend \
		--volume "$(GIT_COMMON_DIR):$(GIT_COMMON_DIR):ro" \
		$(APPLICATION_SERVICE) $(CONTAINER_PYTHON_PROJECT_DIR)/.venv/bin/diff-cover coverage/lcov.info \
		--config-file /workspace/backend/pyproject.toml $(if $(DIFF_BASE),--compare-branch=$(DIFF_BASE))
