from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


def _repository_root() -> Path:
    configured_root = os.getenv("REPO_DIR")
    if configured_root is not None:
        return Path(configured_root)
    return Path(__file__).resolve().parents[2]


def _make(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["make", "SCAFFOLD_PROFILE=react-vite", "PY_DIR=backend", *arguments],
        cwd=_repository_root(),
        check=check,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("target", ["up-ephemeral", "down-ephemeral", "rm-ephemeral"])
@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_ephemeral_refuses_to_mutate_a_persistent_project(
    target: str, environment: str, tmp_path: Path
) -> None:
    marker = tmp_path / "compose-ran"
    compose = tmp_path / "compose.sh"
    compose.write_text(f'touch "{marker}"\n')
    private = tmp_path / "ephemeral.env"
    private.write_text("existing configuration\n")
    result = _make(
        target,
        "DEV_COMPOSE_PROJECT=existing-dev",
        "PROD_COMPOSE_PROJECT=existing-prod",
        f"EPHEMERAL_COMPOSE_PROJECT=existing-{environment}",
        f"EPHEMERAL_ENV_FILE={private}",
        f"COMPOSE_EPHEMERAL=sh {compose}",
        check=False,
    )
    assert result.returncode != 0
    assert "must be distinct from both prod and dev" in result.stderr
    assert not marker.exists()
    assert private.read_text() == "existing configuration\n"


@pytest.mark.parametrize("environment", ["dev", "prod"])
@pytest.mark.parametrize("collision", ["other", "ephemeral"])
def test_rm_requires_a_distinct_project(environment: str, collision: str) -> None:
    other = "prod" if environment == "dev" else "dev"
    collision = other if collision == "other" else collision
    result = _make(
        f"rm-{environment}",
        "CONFIRM=containers",
        f"{other.upper()}_COMPOSE_PROJECT=existing-{other}",
        "EPHEMERAL_COMPOSE_PROJECT=existing-ephemeral",
        f"{environment.upper()}_COMPOSE_PROJECT=existing-{collision}",
        check=False,
    )
    assert result.returncode != 0
    assert f"must be distinct from both {other} and ephemeral" in result.stderr


def test_precommit_runs_as_a_recipe() -> None:
    output = _make("--dry-run", "precommit").stdout
    assert "uv run --project /app --no-sync pre-commit run" in output
    assert '--config ".pre-commit-config.yaml" --all-files' in output
    assert "fe-eslint,fe-prettier" in output
    assert "frontend corepack pnpm lint --max-warnings 0" in output
    assert "frontend corepack pnpm fmt-check" in output


def test_react_profile_dependency_lock_selects_both_package_managers() -> None:
    output = _make("--dry-run", "deps-lock").stdout

    assert "lock_dependencies.py --python-project backend" in output
    assert "--frontend frontend" in output
    assert "deploy/nginx/Dockerfile" in output


def test_react_profile_exposes_django_migration_commands() -> None:
    migrations = _make("--dry-run", "migrations").stdout
    migrate = _make("--dry-run", "migrate").stdout

    assert "python -m app.manage makemigrations" in migrations
    assert "python -m app.manage migrate" in migrate
    assert "run --rm --workdir /app backend uv run --project /app" in migrate
    assert "cd backend/src" not in migrate


def test_react_profile_exposes_django_development_helpers() -> None:
    superuser = _make("--dry-run", "superuser").stdout
    shell = _make("--dry-run", "shell").stdout

    assert superuser.index("python -m app.manage migrate") < superuser.index(
        "python -m app.manage createsuperuser"
    )
    assert "python -m app.manage createsuperuser" in superuser
    assert "python -m app.manage shell" in shell


@pytest.mark.parametrize("environment", ["dev", "prod"])
@pytest.mark.parametrize("confirmation", ["", "volumes", "containers typo"])
def test_rm_requires_valid_confirmation(environment: str, confirmation: str) -> None:
    result = _make(f"rm-{environment}", f"CONFIRM={confirmation}", check=False)
    assert result.returncode != 0
    if confirmation == "volumes":
        assert "Include containers" in result.stderr
    else:
        assert f"Run make rm-{environment} CONFIRM=" in result.stderr
    assert "down " not in result.stdout


@pytest.mark.parametrize("environment", ["dev", "prod"])
@pytest.mark.parametrize("confirm", ["containers", "containers volumes"])
def test_rm_removes_only_selected_compose_resources(environment: str, confirm: str) -> None:
    output = _make(
        "--dry-run", f"rm-{environment}", f"CONFIRM={confirm}", "PROJECT_NAME=tenant"
    ).stdout
    assert f"COMPOSE_PROJECT_NAME=tenant-{environment}" in output
    down = "down -v --remove-orphans" if "volumes" in confirm else "down --remove-orphans"
    assert down in output
    assert "rm -f -- deploy/.env." not in output


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_confirmed_rm_dev_removes_development_volumes_and_profile_cache(profile: str) -> None:
    output = _make(
        "--dry-run",
        "rm-dev",
        "CONFIRM=containers volumes caches",
        "DEV_ENV_FILE=",
        "DEV_COMPOSE_PROFILES=",
        "DEV_DATABASE_URL=",
        f"SCAFFOLD_PROFILE={profile}",
    ).stdout
    assert "down -v --remove-orphans" in output
    for cache in ("frontend/node_modules", "frontend/coverage"):
        if profile == "react-vite":
            assert output.index("down -v --remove-orphans") < output.index(cache)
        else:
            assert cache not in output
    assert " up " not in output
    assert "db.sqlite3" not in output
    assert ".local/backups-dev" not in output


def test_rm_dev_clears_checkout_state_and_preserves_custom_config() -> None:
    items = "CONFIRM=env sqlite legacy-backups"
    default = _make("--dry-run", "rm-dev", items, "DEV_COMPOSE_PROFILES=").stdout
    custom = _make("--dry-run", "rm-dev", items, "DEV_ENV_FILE=/custom/dev.env").stdout
    assert "rm -f -- deploy/.env.dev" in default
    assert "rm -f -- /custom/dev.env" not in custom
    assert "rm -f -- deploy/.env.dev" not in custom
    for path in ("backend/src/app/db.sqlite3", ".local/backups-dev", ".local/recovery-dev.env"):
        assert path in default
    assert "down " not in default
    assert "frontend/node_modules" not in default


@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_rm_with_backups_includes_backup_volumes(tmp_path: Path, environment: str) -> None:
    env = tmp_path / f".env.{environment}"
    env.write_text(
        "DEV_COMPOSE_PROFILES=--profile backup\nDATABASE_URL=postgresql://app:app@db:5432/app\n"
    )
    output = _make(
        "--dry-run",
        f"rm-{environment}",
        "CONFIRM=containers volumes",
        f"{environment.upper()}_ENV_FILE={env}",
    ).stdout
    assert "profiles/immutable-backup/compose.yml" in output
    assert "down -v --remove-orphans" in output


@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_rm_env_only_removes_the_default_file(environment: str) -> None:
    target = f"rm-{environment}"
    default = _make("--dry-run", target, "CONFIRM=env").stdout
    custom = _make(
        "--dry-run",
        target,
        "CONFIRM=env",
        f"{environment.upper()}_ENV_FILE=/custom/{environment}.env",
    ).stdout
    assert f"rm -f -- deploy/.env.{environment}" in default
    assert "rm -f" not in custom
