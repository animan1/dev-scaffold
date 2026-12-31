import importlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_host_ingress import _repo_root

ROOT = _repo_root()
TUNNEL = ROOT / "deploy/remote-db"


@pytest.mark.parametrize("release", [True, False])
@pytest.mark.parametrize(
    "base", ["deploy/docker-compose.dev.yml", "profiles/server-rendered-django/compose.yml"]
)
def test_remote_db_overlay_uses_existing_application_stack(
    base: str, tmp_path: Path, release: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker CLI required for Compose configuration validation")
    profile = "react-vite" if base.startswith("deploy/") else "server-rendered-django"
    inputs = {
        "SQLITE_PATH": "",
        "COMPOSE_PROJECT_NAME": "dev-scaffold",
        "POSTGRES_USER": "operator",
        "POSTGRES_DB": "app",
        "POSTGRES_PASSWORD": "example",
        "HOST_UID": str(os.getuid()),
        "HOST_GID": str(os.getgid()),
        "GIT_COMMON_DIR": str(ROOT / ".git"),
        "REMOTE_DB_BUILD_CONTEXT": str(ROOT),
        "REMOTE_DB_SSH_HOST": "db.example.com",
        "REMOTE_DB_SSH_USER": "operator",
        "REMOTE_DB_SSH_IDENTITY_FILE": str(tmp_path / "identity"),
        "REMOTE_DB_SSH_KNOWN_HOSTS_FILE": str(tmp_path / "known_hosts"),
    }
    overlays = [TUNNEL / "compose.yml", TUNNEL / f"{profile}.compose.yml"]
    if profile == "server-rendered-django":
        overlays.append(TUNNEL / "monitor.compose.yml")
        inputs["COMPOSE_PROFILES"] = "monitoring"
    if release:
        inputs["REMOTE_DB_IMAGE"] = "sha256:" + "a" * 64
        overlays.append(TUNNEL / "release.compose.yml")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / base),
            *(arg for overlay in overlays for arg in ("-f", str(overlay))),
            "config",
            "--format",
            "json",
        ],
        env={**os.environ, **inputs, "DOCKER_HOST": "unix:///nonexistent"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    validation = importlib.import_module("validate_prod_config")

    config = json.loads(result.stdout)
    services = config["services"]
    assert "db" not in services
    consumers = ("backend",) if profile == "react-vite" else ("app", "monitor")
    for name in consumers:
        consumer = services[name]
        assert "DATABASE_URL" not in consumer["environment"]
        assert consumer["environment"]["POSTGRES_HOST"] == "remote-db-tunnel"
        for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
            assert consumer["environment"][key] == inputs[key]
        assert "db" not in consumer["depends_on"]
        assert consumer["depends_on"]["remote-db-tunnel"]["condition"] == "service_healthy"
    tunnel = services["remote-db-tunnel"]
    if release:
        assert "build" not in tunnel
        assert tunnel["image"] == inputs["REMOTE_DB_IMAGE"]
    else:
        assert tunnel["build"]["context"] == str(ROOT)
        assert tunnel["build"]["dockerfile"] == "deploy/remote-db/Dockerfile"
    assert "ports" not in tunnel
    assert tunnel["environment"]["SSH_HOST"] == inputs["REMOTE_DB_SSH_HOST"]
    assert tunnel["environment"]["REMOTE_DB_PORT"] == "15432"
    assert tunnel["read_only"]
    assert tunnel["cap_drop"] == ["ALL"]
    assert "pg_isready" in tunnel["healthcheck"]["test"][1]
    for mount in tunnel["volumes"]:
        assert mount["type"] == "bind" and mount["read_only"]
        assert not mount.get("bind", {}).get("create_host_path", False)
    assert not list(tmp_path.iterdir())  # config must not create missing key paths

    validation.validate(config, consumers[0], interactive=False, dev=not release)
    application = services[consumers[0]]["environment"]
    for url in ("", "sqlite:///dev.db", "postgresql://remote-db-tunnel:5432/app"):
        application["DATABASE_URL"] = url
        with pytest.raises(validation.ConfigurationError, match="DATABASE_URL"):
            validation.validate(config, consumers[0], interactive=False, dev=not release)
    application.pop("DATABASE_URL")
    application["POSTGRES_HOST"] = "db"
    with pytest.raises(validation.ConfigurationError, match="POSTGRES_HOST"):
        validation.validate(config, consumers[0], interactive=False, dev=not release)
    application["POSTGRES_HOST"] = "remote-db-tunnel"
    application.pop("POSTGRES_PASSWORD")
    with pytest.raises(validation.ConfigurationError, match="POSTGRES_PASSWORD"):
        validation.validate(config, consumers[0], interactive=False, dev=not release)
