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


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
def test_environment_selector_keeps_project_guard_and_runtime_file_together(
    environment: str, tmp_path: Path
) -> None:
    private = tmp_path / f"{environment}.env"
    other = "prod" if environment == "dev" else "dev"
    other_file = tmp_path / f"{other}.env"
    output = _make(
        "--dry-run",
        f"rm-{environment}",
        f"up-{environment}-worker-{other}",
        f"{environment.upper()}_ENV_FILE={private}",
        f"{other.upper()}_ENV_FILE={other_file}",
        f"ENV={other.upper()}",
        f"ENV_FILE={other_file}",
    ).stdout
    assert output.count(f'check-project ENV="{environment.upper()}"') == 2
    assert output.count(f'--env-file "{private}"') == 2
    assert f'--env-file "{other_file}"' not in output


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
        "CONFIRM=containers volumes deployment-state",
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
        "CONFIRM=containers volumes deployment-state",
        f"DEV_ENV_FILE={development}",
        f"EPHEMERAL_ENV_FILE={ephemeral}",
        f"PROD_ENV_FILE={production}",
        check=False,
    )
    assert result.returncode != 0
    assert "must be distinct from both dev and ephemeral" in result.stderr


@pytest.mark.parametrize("prepared", [False, True])
def test_project_check_uses_prepared_names_or_preparation_defaults(
    tmp_path: Path, prepared: bool
) -> None:
    development = tmp_path / "dev.env"
    production = tmp_path / "prod.env"
    ephemeral = tmp_path / "ephemeral.env"
    if prepared:
        development.write_text("COMPOSE_PROJECT_NAME='shared-project'\n")
        production.write_text("COMPOSE_PROJECT_NAME=shared-project\n")
    result = _make(
        "check-project",
        "ENV=PROD",
        f"DEV_ENV_FILE={development}",
        f"PROD_ENV_FILE={production}",
        f"EPHEMERAL_ENV_FILE={ephemeral}",
        f"DEV_COMPOSE_PROJECT={'different-dev' if prepared else 'shared-project'}",
        f"PROD_COMPOSE_PROJECT={'different-prod' if prepared else 'shared-project'}",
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
    superuser = _make("--dry-run", "superuser-dev").stdout
    console = _make("--dry-run", "console-dev").stdout

    assert "scripts/application_shell.py" in superuser
    assert '--env-file "deploy/.env.dev" superuser' in superuser
    assert "migrate" not in superuser
    assert "scripts/application_shell.py" in console
    assert '--env-file "deploy/.env.dev" console' in console


@pytest.mark.parametrize("command", ["down", "logs", "ps", "restart", "superuser"])
def test_runtime_commands_require_an_environment(command: str) -> None:
    result = _make("--dry-run", command, check=False)
    assert result.returncode != 0
    assert "No rule to make target" in result.stderr


def test_down_preserves_development_volumes() -> None:
    output = _make("--dry-run", "down-dev").stdout
    assert "scripts/down.py" in output
    assert "down -v" not in output


@pytest.mark.parametrize(
    ("environment", "suggested"),
    [
        (
            "dev",
            "containers volumes env sqlite legacy-backups caches deployment-state release-records backups",
        ),
        ("prod", "containers deployment-state release-records"),
        ("ephemeral", "containers volumes deployment-state backups"),
    ],
)
def test_rm_requires_explicit_confirmation(environment: str, suggested: str) -> None:
    target = f"rm-{environment}"
    result = _make(target, check=False)
    assert result.returncode != 0
    assert f'make rm-{environment} CONFIRM="{suggested}"' in result.stderr
    assert (
        "https://github.com/animan1/dev-scaffold/blob/main/docs/makefile-design.md#command-results"
        in result.stderr
    )
    assert _make(target, "CONFIRM=volumes", check=False).returncode != 0
    assert _make(target, "CONFIRM=containers typo", check=False).returncode != 0
    assert _make(target, f"CONFIRM={target}", check=False).returncode != 0


def test_confirmed_rm_dev_removes_development_volumes_and_cache() -> None:
    output = _make(
        "--dry-run", "rm-dev", "CONFIRM=containers volumes caches", "DEV_ENV_FILE=", "DATABASE_URL="
    ).stdout
    assert "scripts/rm.py" in output
    assert '--confirm "containers volumes caches"' in output


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("environment", ["dev", "ephemeral"])
def test_rm_backups(environment: str, tmp_path: Path, shared: bool) -> None:
    common = tmp_path / "common"
    common.write_text("SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n")
    dev = tmp_path / "dev.env"
    prod = tmp_path / "prod.env"
    local = tmp_path / "working"
    published = tmp_path / "published"
    for path in (local, published):
        (path / "keys").mkdir(parents=True)
        (path / "config").write_text("repository")
        (path / "unrelated").touch()
    dev.write_text(
        f"COMPOSE_PROJECT_NAME=cleanup-{environment}\nBACKUP_LOCAL_PATH={local}\n"
        f"BACKUP_PUBLICATION_PATH={published}\n"
    )
    prod.write_text(
        f"COMPOSE_PROJECT_NAME=cleanup-prod\nBACKUP_PUBLICATION_PATH={published if shared else tmp_path / 'prod'}\n"
    )
    result = subprocess.run(
        [
            "make",
            "-f",
            str(_repository_root() / "Makefile"),
            f"rm-{environment}",
            "CONFIRM=backups",
            f"COMMON_ENV_FILE={common}",
            f"{environment.upper()}_ENV_FILE={dev}",
            f"PROD_ENV_FILE={prod}",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert (result.returncode != 0) == shared, result.stderr
    for path in (local, published):
        assert (path / "config").exists() == shared
        assert (path / "keys").exists() == shared
        assert (path / "unrelated").exists()


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
def test_rm_clears_checkout_state_and_preserves_custom_config(
    tmp_path: Path, custom: bool, linked: bool, environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    common = tmp_path / "common.env"
    common.write_text("SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n")
    default_env = checkout / (
        ".tmp/ephemeral.env" if environment == "ephemeral" else f"deploy/.env.{environment}"
    )
    custom_env = tmp_path / "custom.env"
    local = checkout / ".local"
    if linked:
        external = tmp_path / "external"
        external.mkdir()
        local.symlink_to(external, target_is_directory=True)
    sqlite = [
        checkout / f"backend/src/app/cases/demo.sqlite3{suffix}"
        for suffix in ("", "-journal", "-wal", "-shm")
    ]
    backups = [
        local / name
        for name in (
            f"backups-{environment}",
            f"backups-{environment}.password",
            f"recovery-{environment}.env",
        )
    ]
    cache = checkout / "frontend/node_modules"
    for path in (default_env, custom_env, *sqlite, *backups, cache):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    default_env.write_text(f"COMPOSE_PROJECT_NAME=cleanup-{environment}\n")
    custom_env.write_text(f"COMPOSE_PROJECT_NAME=cleanup-{environment}\n")
    selected = custom_env if custom else default_env
    if environment == "dev":
        with selected.open("a") as stream:
            stream.write("SQLITE_PATH=cases/demo.sqlite3\n")
    untouched = checkout / "backend/src/app/db.sqlite3"
    untouched.write_text("other database")
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nexit 1\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    result = subprocess.run(
        [
            "make",
            "-f",
            str(_repository_root() / "Makefile"),
            f"rm-{environment}",
            "CONFIRM=env sqlite legacy-backups caches",
            f"COMMON_ENV_FILE={common}",
            f"{environment.upper()}_ENV_FILE={custom_env if custom else default_env}",
        ],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert default_env.exists() == custom
    assert custom_env.exists() and not cache.exists()
    assert all(path.exists() == (environment != "dev") for path in sqlite)
    assert untouched.read_text() == "other database"
    assert all(path.exists() == linked for path in backups)
