from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
def test_config_writes_a_private_model_and_prints_only_its_path(
    environment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(os.getenv("REPO_DIR", Path(__file__).resolve().parents[2]))
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=custom-{environment}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
    )
    manifest = tmp_path / "release.env"
    manifest.write_text("RELEASE_BACKEND_IMAGE=local/backend:test\n")
    docker = tmp_path / "docker"
    log = tmp_path / "docker.log"
    docker.write_text(
        '#!/bin/sh\nprintf "%s %s\\n" "$COMPOSE_PROJECT_NAME" "$*" > "$DOCKER_LOG"\n'
        'printf \'{"services":{"backend":{"environment":{"SECRET":"fixture"}}}}\\n\'\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    output = checkout / ".local/config" / f"{environment}.json"
    output.parent.mkdir(parents=True)
    output.write_text("old")
    output.chmod(0o644)

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "-f",
            str(root / "Makefile"),
            f"config-{environment}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=checkout,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == f".local/config/{environment}.json\n"
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert (
        json.loads(output.read_text())["services"]["backend"]["environment"]["SECRET"] == "fixture"
    )
    command = log.read_text().strip()
    assert command.startswith(f"custom-{environment} compose ")
    assert command.endswith(" config --format json")
    assert (str(manifest) in command) == (environment != "dev")
