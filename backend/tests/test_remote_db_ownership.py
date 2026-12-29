import os
import subprocess
from pathlib import Path

import pytest
from test_host_ingress import _repo_root


@pytest.mark.parametrize(
    "target",
    (
        "migrate-prod",
        "backup-prod",
        "backup-test-prod",
        "restore-prod",
        "up-prod-backup",
        "up-prod-db",
        "up-prod",
    ),
)
def test_remote_db_client_rejects_local_maintenance(tmp_path: Path, target: str) -> None:
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    private = tmp_path / "client.env"
    private.write_text(
        "COMPOSE_PROJECT_NAME=client-prod\nREMOTE_DB_TUNNEL=1\n"
        "APPLICATION_SOURCE=release\nHOST_INGRESS=1\nREQUIRE_RELEASE_VALIDATION=0\n"
        f"DEPLOYMENT_STATE_PATH={state}\n"
    )
    manifest = tmp_path / "release.env"
    manifest.write_text("SCAFFOLD_PROFILE=react-vite\n")
    calls = tmp_path / "calls"
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\necho "$*" >> "$LOG"\n'
        """echo '{"services":{"db":{}}}'\n"""
    )
    docker.chmod(0o755)
    result = subprocess.run(
        [
            "make",
            target,
            f"PROD_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
            "BACKUP_SNAPSHOT=abcdef01",
            "CONFIRM=restore-prod",
        ],
        cwd=_repo_root(),
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "LOG": str(calls)},
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    if target == "up-prod":
        assert "requires the tunnel" in result.stderr
        assert all(line.endswith("config --format json") for line in calls.read_text().splitlines())
    else:
        assert "on the database host" in result.stderr
        assert not calls.exists()
