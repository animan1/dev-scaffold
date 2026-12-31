import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_host_ingress import _production_checkout, _production_common, _repo_root


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("value", ["", "16432", "65536"])
def test_database_host_publishes_only_on_loopback(tmp_path: Path, profile: str, value: str) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker CLI required for Compose configuration validation")
    _production_checkout(tmp_path)
    common = _production_common(tmp_path, profile)
    root = _repo_root()
    overlay = Path("deploy/remote-db/listen.compose.yml")
    (tmp_path / overlay.parent).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(root / overlay, tmp_path / overlay)
    private = tmp_path / "deploy/.env.prod"
    private.write_text(
        "HOST_INGRESS=1\nLOCAL_TLS=0\nHTTP_PORT=19080\n"
        "DJANGO_SECRET_KEY=example\nDJANGO_ALLOWED_HOSTS=localhost\n"
        "POSTGRES_USER=postgres\nPOSTGRES_PASSWORD=postgres\nPOSTGRES_DB=app\n"
        f"POSTGRES_LOOPBACK_PORT={value}\n"
    )
    command = ["make", "-f", str(root / "Makefile"), common, ".prod-compose-config"]
    env = {**os.environ, "DOCKER_HOST": "unix:///nonexistent", "PROJECT_NAME": "dev-scaffold"}
    result = subprocess.run(command, cwd=tmp_path, env=env, text=True, capture_output=True)
    if value == "65536":
        assert result.returncode != 0
        assert "POSTGRES_LOOPBACK_PORT" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    database = json.loads(result.stdout)["services"]["db"]
    if not value:
        assert not database.get("ports")
        return
    (port,) = database["ports"]
    assert port["host_ip"] == "127.0.0.1"
    assert int(port["published"]) == 16432
    assert port["target"] == 5432


def test_listener_cannot_switch_sqlite_to_postgres(tmp_path: Path) -> None:
    _production_checkout(tmp_path)
    (tmp_path / "backend/src/app").mkdir(parents=True, exist_ok=True)
    common = _production_common(tmp_path, "react-vite")
    (tmp_path / "deploy/.env.dev").write_text(
        "SQLITE_PATH=db.sqlite3\nPOSTGRES_LOOPBACK_PORT=15432\n"
    )
    result = subprocess.run(
        ["make", "-f", str(_repo_root() / "Makefile"), common, ".dev-compose-config"],
        cwd=tmp_path,
        env={**os.environ, "DOCKER_HOST": "unix:///nonexistent"},
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "POSTGRES_LOOPBACK_PORT requires a local PostgreSQL service" in result.stderr
