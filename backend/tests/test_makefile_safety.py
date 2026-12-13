from __future__ import annotations

import os
import runpy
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


@pytest.mark.parametrize("environment", ["dev", "ephemeral"])
def test_rm_prod_requires_a_distinct_project(environment: str) -> None:
    result = _make(
        "rm-prod",
        "CONFIRM=containers",
        "DEV_COMPOSE_PROJECT=existing-dev",
        "EPHEMERAL_COMPOSE_PROJECT=existing-ephemeral",
        f"PROD_COMPOSE_PROJECT=existing-{environment}",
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


def test_down_preserves_development_volumes() -> None:
    output = _make("--dry-run", "down-dev", "DEV_ENV_FILE=").stdout
    assert (
        "docker compose --project-directory deploy -f deploy/docker-compose.dev.yml down" in output
    )
    assert "down -v" not in output


def test_rm_dev_requires_explicit_confirmation() -> None:
    result = _make("rm-dev", check=False)
    assert result.returncode != 0
    assert (
        'CONFIRM="containers volumes env sqlite legacy-backups published-backups caches"'
        in result.stderr
    )
    assert _make("rm-dev", "CONFIRM=volumes", check=False).returncode != 0
    assert _make("rm-dev", "CONFIRM=containers typo", check=False).returncode != 0


def test_confirmed_rm_dev_removes_development_volumes_and_cache() -> None:
    output = _make(
        "--dry-run", "rm-dev", "CONFIRM=containers volumes caches", "DEV_ENV_FILE="
    ).stdout
    assert (
        "docker compose --project-directory deploy -f deploy/docker-compose.dev.yml --profile '*' down -v"
        in output
    )
    assert output.index("down -v --remove-orphans") < output.index("frontend/node_modules")
    assert output.index("down -v --remove-orphans") < output.index("frontend/coverage")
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


def test_rm_dev_with_backups_skips_publication_bind(tmp_path: Path) -> None:
    env = tmp_path / ".env.dev"
    env.write_text(
        "DEV_COMPOSE_PROFILES=--profile backup\nDATABASE_URL=postgresql://app:app@db:5432/app\n"
    )
    output = _make(
        "--dry-run", "rm-dev", "CONFIRM=containers volumes", f"DEV_ENV_FILE={env}"
    ).stdout
    assert "profiles/immutable-backup/compose.yml" in output
    assert "profiles/immutable-backup/publication.compose.yml" not in output
    assert "down -v --remove-orphans" in output


def test_rm_dev_removes_publication_only_when_selected() -> None:
    items = "CONFIRM=containers volumes env published-backups"
    output = _make("--dry-run", "rm-dev", items, "DEV_ENV_FILE=deploy/.env.dev").stdout
    assert output.index("down -v --remove-orphans") < output.index("remove_publication.py")
    assert output.index("remove_publication.py") < output.index("rm -f -- deploy/.env.dev")
    preserve = _make("--dry-run", "rm-dev", "CONFIRM=containers volumes env").stdout
    assert "remove_publication.py" not in preserve


@pytest.mark.parametrize("shared_with_prod", [False, True])
@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_publication_cleanup_preserves_other_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shared_with_prod: bool, environment: str
) -> None:
    scripts = _repository_root() / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    namespace = runpy.run_path(str(scripts / "remove_publication.py"))
    remove = namespace["remove_publication"]
    dev_env, prod_env = tmp_path / ".env.dev", tmp_path / ".env.prod"
    dev_env.touch()
    prod_env.touch()
    dev = tmp_path / "dev"
    prod = dev if shared_with_prod else tmp_path / "prod"
    for repository in {dev, prod}:
        (repository / "snapshots").mkdir(parents=True)
        (repository / "config").touch()
    monkeypatch.setitem(
        remove.__globals__,
        "read_prod_inputs",
        lambda env: {"BACKUP_PUBLICATION_PATH": str(dev if env == dev_env else prod)},
    )
    selected_env, other_env = (dev_env, prod_env) if environment == "dev" else (prod_env, dev_env)
    selected, other = (dev, prod) if environment == "dev" else (prod, dev)
    if shared_with_prod:
        with pytest.raises(namespace["ConfigurationError"], match="overlaps the other environment"):
            remove(selected_env, other_env, f"dev-scaffold-{environment}", environment=environment)
    else:
        remove(selected_env, other_env, f"dev-scaffold-{environment}", environment=environment)
        assert not selected.exists()
    assert (other / "config").is_file()
