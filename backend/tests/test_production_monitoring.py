from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from compose_test_settings import read_compose_model


def _repository_root() -> Path:
    configured_root = os.getenv("REPO_DIR")
    if configured_root is not None:
        return Path(configured_root)
    return Path(__file__).resolve().parents[2]


def _make(*arguments: str) -> str:
    result = subprocess.run(
        ["make", "--dry-run", "SCAFFOLD_PROFILE=react-vite", *arguments],
        cwd=_repository_root(),
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_production_operational_check_runs_once(profile: str) -> None:
    output = _make("monitor-check-prod", f"SCAFFOLD_PROFILE={profile}")
    assert "scripts/monitor_check.py" in output
    assert '--env-file "deploy/.env.prod"' in output
    assert "--watch" not in output

    external = _make("monitor-check-external-prod", f"SCAFFOLD_PROFILE={profile}")
    assert "scripts/external_monitor_check.py" in external
    assert '--env-file "deploy/.env.prod"' in external
    assert "--manifest" in external


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("monitoring", ["0", "1"])
def test_external_monitor_check_runs_once_without_enabling_the_watcher(
    profile: str, monitoring: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository_root()
    private = tmp_path / "prod.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=monitor-prod\nSCAFFOLD_PROFILE={profile}\n"
        f"SCAFFOLD_BACKUP_PROFILE=none\nAPPLICATION_SOURCE=release\nMONITORING={monitoring}\n"
    )
    manifest = tmp_path / "release.env"
    manifest.write_text("RELEASE_BACKEND_IMAGE=local/backend:test\n")
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\nprintf "%s %s %s\\n" "$COMPOSE_PROJECT_NAME" "$MONITOR_SECRETS_DIR" "$*" >> "$DOCKER_LOG"\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    result = subprocess.run(
        [
            "make",
            "monitor-check-external-prod",
            f"PROD_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    (command,) = log.read_text().splitlines()
    assert command.startswith(f"monitor-prod {root / 'deploy/secrets'} compose ")
    assert command.count("-f deploy/docker-compose.external-monitoring.yml") == 1
    assert "--profile monitoring" in command
    assert command.endswith(
        "run --rm --no-deps --pull never monitor python -m app.manage monitor_operational_integrity"
    )
    assert f"MONITORING={monitoring}\n" in private.read_text()


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize(
    ("profile", "application"), [("react-vite", "backend"), ("server-rendered-django", "app")]
)
def test_monitor_check_uses_prepared_runtime_without_starting_dependencies(
    environment: str,
    profile: str,
    application: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=monitor-{environment}\nSCAFFOLD_PROFILE={profile}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
    )
    manifest = tmp_path / "release.env"
    manifest.write_text("RELEASE_BACKEND_IMAGE=local/backend:test\n")
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\nprintf "%s %s\\n" "$COMPOSE_PROJECT_NAME" "$*" >> "$DOCKER_LOG"\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    result = subprocess.run(
        [
            "make",
            f"monitor-check-{environment}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    (command,) = log.read_text().splitlines()
    assert command.startswith(f"monitor-{environment} compose ")
    assert command.endswith(
        f"run --rm --no-deps --pull never {application} python -m app.manage monitor_operational_integrity"
    )
    assert (str(manifest) in command) == (environment != "dev")


def test_production_monitor_target_follows_service_logs() -> None:
    logs = _make("logs-prod-monitor")
    assert "scripts/logs.py" in logs
    assert '--follow "monitor"' in logs


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs Docker Compose client")
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_monitoring_config_resolves_without_a_daemon(profile: str, tmp_path: Path) -> None:
    root = _repository_root()
    common = tmp_path / "common.env"
    common.write_text(
        (root / "deploy/.env.common").read_text().replace("MONITORING=0", "MONITORING=1")
    )
    manifest = tmp_path / "release.env"
    manifest.write_text(
        "RELEASE_BACKEND_IMAGE=local/backend:test\nRELEASE_WEB_IMAGE=local/web:test\n"
    )
    subprocess.run(
        [
            "make",
            "prepare-ephemeral",
            f"COMMON_ENV_FILE={common}",
            f"SCAFFOLD_PROFILE={profile}",
            "SCAFFOLD_BACKUP_PROFILE=none",
            f"EXTRA_ARGS=--profile {profile} --backup-profile none",
            "DOCKER_HOST=unix:///nonexistent",
            f"EPHEMERAL_ENV_FILE={tmp_path / 'ephemeral.env'}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=root,
        capture_output=True,
        check=True,
        text=True,
    )
    model = json.loads(
        read_compose_model(
            root,
            tmp_path / "checkout",
            "config-ephemeral",
            f"COMMON_ENV_FILE={common}",
            "DOCKER_HOST=unix:///nonexistent",
            f"EPHEMERAL_ENV_FILE={tmp_path / 'ephemeral.env'}",
            f"RELEASE_FILE={manifest}",
        )
    )
    monitor = model["services"].get("monitor", {})
    assert (monitor.get("environment", {}).get("MONITOR_NOTIFICATION_BACKEND") == "external") == (
        profile == "react-vite"
    )


def test_backup_status_volume_is_shared_with_operational_monitor() -> None:
    compose = (_repository_root() / "deploy/docker-compose.prod.yml").read_text()
    assert compose.count("backup_status:/backup-status:ro") == 2


def test_external_adapter_does_not_replace_monitor_service() -> None:
    root = _repository_root()
    compose = (root / "deploy/docker-compose.prod.yml").read_text()
    adapter = (root / "deploy/docker-compose.external-monitoring.yml").read_text()
    assert "  monitor:" in compose
    assert "monitor_operational_integrity" in compose
    assert "MONITOR_NOTIFICATION_BACKEND: external" in adapter
    assert not (root / "backend/src/app/deadman.py").exists()
