PYTHON_PROJECT_DIR := profiles/server-rendered-django
SMOKE_HOME_PATTERN := <main
DEV_COMPOSE_FILE := profiles/server-rendered-django/compose.yml
COMPOSE_PROJECT_DIR := .
CONTAINER_PYTHON_PROJECT_DIR := /workspace/profiles/server-rendered-django
APPLICATION_SERVICE := app
PROD_WEB_SERVICE := web
RELEASE_COMPOSE_FILE := profiles/server-rendered-django/release.compose.yml
STANDALONE_COMPOSE_FILE := profiles/server-rendered-django/standalone.compose.yml
PROD_COMPOSE_FILES = -f $(RELEASE_COMPOSE_FILE) \
	$(if $(filter 0,$(HOST_INGRESS)),-f $(STANDALONE_COMPOSE_FILE))
EPHEMERAL_STANDALONE_OVERLAY = $(STANDALONE_COMPOSE_FILE)
EPHEMERAL_COMPOSE_FILES = -f $(RELEASE_COMPOSE_FILE) $(addprefix -f ,$(EPHEMERAL_INGRESS_OVERLAY))

RELEASE_BACKEND_CONTEXT := .
RELEASE_BACKEND_DOCKERFILE := profiles/server-rendered-django/backend.Dockerfile
RELEASE_WEB_DOCKERFILE := profiles/server-rendered-django/release-nginx.Dockerfile
DEPENDENCY_IMAGE_FILES := $(RELEASE_BACKEND_DOCKERFILE) $(RELEASE_WEB_DOCKERFILE) \
	$(DEV_COMPOSE_FILE) $(RELEASE_COMPOSE_FILE) $(STANDALONE_COMPOSE_FILE)
RELEASE_BACKEND_USER := app
RELEASE_WEB_USER := nginx

EPHEMERAL_MEDIA_SMOKE := /media/release-smoketest.txt
