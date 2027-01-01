import json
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


def test_remote_db_maintenance_stays_on_database_host(tmp_path: Path) -> None:
    root = _repo_root()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    image = "sha256:" + "a" * 64
    private = tmp_path / "client.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=client-prod\nDEPLOYMENT_STATE_PATH={state}\n"
        "REMOTE_DB_TUNNEL=1\nHOST_INGRESS=1\n"
        "APPLICATION_SOURCE=release\nREQUIRE_RELEASE_VALIDATION=0\n"
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"RELEASE_REVISION={revision}\nSCAFFOLD_PROFILE=react-vite\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\n"
    )
    calls = tmp_path / "calls"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") echo "$MODEL" ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        '  image*) echo "linux/arm64 $REMOTE_DB_IMAGE" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    services: dict[str, dict[str, object]] = {
        name: {"image": image} for name in ("backend", "nginx", "remote-db-tunnel")
    }
    services["backend"]["environment"] = {
        "RELEASE_REVISION": revision,
        "DJANGO_SECRET_KEY": "example",
        "DJANGO_ALLOWED_HOSTS": "127.0.0.1",
        "POSTGRES_HOST": "remote-db-tunnel",
        "POSTGRES_DB": "app",
        "POSTGRES_USER": "app",
        "POSTGRES_PASSWORD": "fake",
    }
    services["nginx"]["ports"] = [{"host_ip": "127.0.0.1", "published": "19080"}]
    environment = dict(
        os.environ,
        REMOTE_DB_IMAGE=image,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        LOG=str(calls),
        MODEL=json.dumps({"services": services}),
    )
    command = ["make", f"PROD_ENV_FILE={private}", f"RELEASE_FILE={manifest}"]
    result = subprocess.run(
        [*command, "up-prod"], cwd=root, env=environment, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    log = calls.read_text()
    assert "up -d --wait --no-build --pull never remote-db-tunnel" in log
    assert "app.manage check" in log
    assert "migrate" not in log
    assert "backup once" not in log
