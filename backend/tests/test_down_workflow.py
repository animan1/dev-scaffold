from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        ("down", "down --remove-orphans"),
        ("ps", "ps"),
        ("logs", "logs -f --tail=200"),
        ("shell", "exec {application} bash"),
        ("console", "exec {application} python -m app.manage shell"),
        ("superuser", "exec {application} python -m app.manage createsuperuser"),
    ],
)
def test_project_commands_use_prepared_project_without_a_release_manifest(
    environment: str,
    profile: str,
    command: str,
    arguments: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path(os.getenv("REPO_DIR", Path(__file__).resolve().parents[2]))
    project = f"custom-{environment}"
    env_files = {name: tmp_path / f"{name}.env" for name in ("dev", "prod", "ephemeral")}
    for name, path in env_files.items():
        path.write_text(
            f"COMPOSE_PROJECT_NAME={project if name == environment else f'other-{name}'}\n"
            f"SCAFFOLD_PROFILE={profile if name == environment else 'react-vite'}\n"
        )
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$DOCKER_LOG"\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "unrelated-project")

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            f"{command}-{environment}",
            *(f"{name.upper()}_ENV_FILE={path}" for name, path in env_files.items()),
            f"RELEASE_FILE={tmp_path / 'missing.env'}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    application = "app" if profile == "server-rendered-django" else "backend"
    assert log.read_text().splitlines() == [
        f"compose --project-name {project} {arguments.format(application=application)}"
    ]


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize(
    ("command", "service", "arguments"),
    [
        ("logs", "backup", "logs --tail=200 backup"),
        ("logs", "monitor", "logs -f monitor"),
        ("logs", "custom-service", "logs -f --tail=200 custom-service"),
        ("ps", "custom-service", "ps custom-service"),
        ("shell", "{application}", "exec {application} bash"),
        ("shell", "custom-service", "exec custom-service sh"),
    ],
)
def test_service_commands_preserve_the_requested_service(
    profile: str,
    environment: str,
    command: str,
    service: str,
    arguments: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path(os.getenv("REPO_DIR", Path(__file__).resolve().parents[2]))
    application = "app" if profile == "server-rendered-django" else "backend"
    selected = service.format(application=application)
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=custom-{environment}\nSCAFFOLD_PROFILE={profile}\n"
        "SCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
    )
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$DOCKER_LOG"\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    result = subprocess.run(
        [
            "make",
            f"{command}-{environment}-{selected}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={tmp_path / 'missing.env'}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines() == [
        f"compose --project-name custom-{environment} {arguments.format(application=application)}"
    ]


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("service", ["custom-service", "unknown-service"])
def test_service_down_checks_the_prepared_model_without_a_release_manifest(
    environment: str, profile: str, service: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.getenv("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=custom-{environment}\nSCAFFOLD_PROFILE={profile}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
    )
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in *"config --no-interpolate --services") echo custom-service ;; esac\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    result = subprocess.run(
        [
            "make",
            f"down-{environment}-{service}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={tmp_path / 'missing.env'}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    calls = log.read_text().splitlines()
    assert calls[0].endswith(" config --no-interpolate --services")
    assert str(private) in calls[0]
    assert str(tmp_path / "missing.env") not in calls[0]
    if service == "custom-service":
        assert result.returncode == 0, result.stderr
        assert calls[1:] == [f"compose --project-name custom-{environment} stop {service}"]
    else:
        assert result.returncode != 0
        assert f"does not include service {service}" in result.stderr
        assert len(calls) == 1


@pytest.mark.parametrize("project", ["", "protected-prod"])
def test_down_rejects_missing_or_shared_prepared_project(
    project: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.getenv("REPO_DIR", Path(__file__).resolve().parents[2]))
    private = tmp_path / "dev.env"
    private.write_text(f"COMPOSE_PROJECT_NAME={project}\n")
    production = tmp_path / "prod.env"
    production.write_text("COMPOSE_PROJECT_NAME=protected-prod\n")
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\ntouch "$DOCKER_LOG"\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "down-dev",
            f"DEV_ENV_FILE={private}",
            f"PROD_ENV_FILE={production}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "COMPOSE_PROJECT_NAME" in result.stderr or "must be distinct" in result.stderr
    assert not log.exists()
