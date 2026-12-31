ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.8.17-python3.12-bookworm-slim@sha256:c6fad5e08092142ea53fc03cbebb6304c5d06a25dd53ab450114f6c5f03376a7
ARG PYTHON_IMAGE=python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7
FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/workspace/backend/src

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home app

COPY --from=uv /usr/local/bin/uv /usr/local/bin/uvx /usr/local/bin/

WORKDIR /workspace/profiles/server-rendered-django
COPY profiles/server-rendered-django/pyproject.toml profiles/server-rendered-django/uv.lock ./

FROM base AS development

RUN apt-get update \
    && apt-get install --yes --no-install-recommends git make \
    && rm -rf /var/lib/apt/lists/* \
    && uv sync --frozen --all-extras \
    && chown -R app:app /opt/venv /home/app \
    && git config --system --add safe.directory /workspace

USER app
WORKDIR /workspace/backend
COPY --chown=app:app backend/ .

CMD ["uv", "run", "python", "-m", "app.manage", "runserver", "0.0.0.0:8000"]

FROM base AS prod

ENV DJANGO_SETTINGS_MODULE=app.project.settings.prod

RUN uv sync --frozen --no-dev \
    && mkdir -p /media /static /workspace/backend \
    && chown -R app:app /opt/venv /workspace/backend /home/app /media /static

USER app
WORKDIR /workspace/backend
COPY --chown=app:app backend/src ./src
RUN POSTGRES_HOST=db POSTGRES_USER=app POSTGRES_DB=app POSTGRES_PASSWORD=app \
    DJANGO_SECRET_KEY=build-only-not-for-runtime \
    python -m app.manage collectstatic --noinput

CMD ["gunicorn", "app.project.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "60"]
