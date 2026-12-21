from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from compose_test_settings import compose_test_settings


def _repository_root() -> Path:
    configured_root = os.getenv("REPO_DIR")
    if configured_root is not None:
        return Path(configured_root)
    return Path(__file__).resolve().parents[2]


def _make(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    with compose_test_settings(
        _repository_root(), "SCAFFOLD_PROFILE=react-vite", *arguments
    ) as configured:
        return subprocess.run(
            ["make", "SCAFFOLD_PROFILE=react-vite", "PY_DIR=backend", *configured],
            cwd=_repository_root(),
            check=check,
            capture_output=True,
            text=True,
        )


@pytest.mark.parametrize("target", ["up-ephemeral", "down-ephemeral", "rm-ephemeral"])
@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_ephemeral_refuses_to_mutate_a_persistent_project(
    target: str, environment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "compose-ran"
    docker = tmp_path / "docker"
    docker.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    private = tmp_path / "ephemeral.env"
    private.write_text(f"HOST_INGRESS=0\nCOMPOSE_PROJECT_NAME=existing-{environment}\n")
    development = tmp_path / "dev.env"
    production = tmp_path / "prod.env"
    development.write_text("COMPOSE_PROJECT_NAME=existing-dev\n")
    production.write_text("COMPOSE_PROJECT_NAME=existing-prod\n")
    result = _make(
        target,
        f"DEV_ENV_FILE={development}",
        f"PROD_ENV_FILE={production}",
        f"EPHEMERAL_ENV_FILE={private}",
        check=False,
    )
    assert result.returncode != 0
    assert "must be distinct from both prod and dev" in result.stderr
    assert not marker.exists()
    assert private.read_text() == f"HOST_INGRESS=0\nCOMPOSE_PROJECT_NAME=existing-{environment}\n"


@pytest.mark.parametrize("environment", ["dev", "ephemeral"])
@pytest.mark.parametrize("target", ["prepare-prod", "rm-prod"])
def test_prod_requires_a_distinct_project(target: str, environment: str, tmp_path: Path) -> None:
    development = tmp_path / "dev.env"
    production = tmp_path / "prod.env"
    ephemeral = tmp_path / "ephemeral.env"
    development.write_text("COMPOSE_PROJECT_NAME=existing-dev\n")
    production.write_text(f"COMPOSE_PROJECT_NAME=existing-{environment}\n")
    ephemeral.write_text("COMPOSE_PROJECT_NAME=existing-ephemeral\n")
    result = _make(
        target,
        "CONFIRM=rm-prod",
        f"DEV_ENV_FILE={development}",
        f"EPHEMERAL_ENV_FILE={ephemeral}",
        f"PROD_ENV_FILE={production}",
        check=False,
    )
    assert result.returncode != 0
    assert "must be distinct from both dev and ephemeral" in result.stderr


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
    migrate = _make("--dry-run", "migrate-dev").stdout

    assert "python -m app.manage makemigrations" in migrations
    assert "scripts/migrate.py" in migrate
    assert "cd backend/src" not in migrate


def test_react_profile_exposes_django_development_helpers() -> None:
    superuser = _make("--dry-run", "superuser").stdout
    console = _make("--dry-run", "console-dev").stdout

    assert superuser.index("scripts/migrate.py") < superuser.index(
        "python -m app.manage createsuperuser"
    )
    assert "python -m app.manage createsuperuser" in superuser
    assert "scripts/application_shell.py" in console
    assert '--env-file "deploy/.env.dev" console' in console


@pytest.mark.parametrize("command", ["down", "logs", "ps", "restart"])
def test_runtime_commands_require_an_environment(command: str) -> None:
    result = _make("--dry-run", command, check=False)
    assert result.returncode != 0
    assert "No rule to make target" in result.stderr


def test_down_preserves_development_volumes() -> None:
    output = _make("--dry-run", "down-dev").stdout
    assert "scripts/down.py" in output
    assert "down -v" not in output


def test_rm_dev_requires_explicit_confirmation() -> None:
    result = _make("rm-dev", check=False)
    assert result.returncode != 0
    assert (
        'make rm-dev CONFIRM="containers volumes env sqlite legacy-backups caches"' in result.stderr
    )
    assert _make("rm-dev", "CONFIRM=volumes", check=False).returncode != 0
    assert _make("rm-dev", "CONFIRM=containers typo", check=False).returncode != 0


def test_confirmed_rm_dev_removes_development_volumes_and_cache() -> None:
    output = _make(
        "--dry-run", "rm-dev", "CONFIRM=containers volumes caches", "DEV_ENV_FILE=", "DATABASE_URL="
    ).stdout
    assert "scripts/deployment_history.py" in output
    assert "--remove" in output
    assert output.index("scripts/deployment_history.py") < output.index("frontend/node_modules")
    assert output.index("scripts/deployment_history.py") < output.index("frontend/coverage")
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
