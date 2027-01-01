import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_host_ingress import (
    _production_checkout,
    _production_common,
    _repo_root,
)

ROOT = _repo_root()
TUNNEL = ROOT / "deploy/remote-db"


def _project_checkout(tmp_path: Path, enabled: bool, profile: str) -> dict[str, str]:
    if not shutil.which("docker"):
        pytest.skip("Docker CLI required for Compose configuration validation")
    _production_checkout(tmp_path)
    _production_common(tmp_path, profile)
    deploy = tmp_path / "deploy"
    for name in (".env.prod.example", "setup-env.sh"):
        shutil.copyfile(ROOT / "deploy" / name, deploy / name)
    shutil.copytree(TUNNEL, deploy / "remote-db")
    settings = "DJANGO_SECRET_KEY=example\nDJANGO_ALLOWED_HOSTS=localhost,127.0.0.1\n"
    settings += "HOST_INGRESS=1\nLOCAL_TLS=0\nHTTP_PORT=19080\n"
    settings += "POSTGRES_USER=postgres\nPOSTGRES_PASSWORD=postgres\nPOSTGRES_DB=app\n"
    if enabled:
        settings += "SCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
        settings += (
            "REMOTE_DB_TUNNEL=1\n"
            "REMOTE_DB_SSH_HOST=db.example.com\nREMOTE_DB_SSH_USER=operator\n"
            f"REMOTE_DB_SSH_IDENTITY_FILE={tmp_path}/identity\n"
            f"REMOTE_DB_SSH_KNOWN_HOSTS_FILE={tmp_path}/known_hosts\n"
        )
    (deploy / ".env.prod").write_text(settings)
    environment = {
        **os.environ,
        "DOCKER_HOST": "unix:///nonexistent",
        "REMOTE_DB_IMAGE": "sha256:" + "a" * 64,
        "COMPOSE_PROFILES": "monitoring",
        "GIT_COMMON_DIR": str(ROOT / ".git"),
        "PROJECT_NAME": "dev-scaffold",
    }
    return environment


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_private_setting_selects_production_tunnel(
    tmp_path: Path, enabled: bool, profile: str
) -> None:
    environment = _project_checkout(tmp_path, enabled, profile)
    result = subprocess.run(
        [
            "make",
            "-f",
            str(ROOT / "Makefile"),
            "COMMON_ENV_FILE=deploy/.env.common",
            ".prod-compose-config",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert "consumer" not in services  # extends must not add another runtime service
    assert ("remote-db-tunnel" in services) is enabled
    app = services["backend" if profile == "react-vite" else "app"]
    if enabled:
        assert services["remote-db-tunnel"]["image"] == environment["REMOTE_DB_IMAGE"]
        assert "build" not in services["remote-db-tunnel"]
        assert "db" not in services
        assert "backup" not in services
        assert "backup-init" not in services
        assert "db" not in app["depends_on"]
        for consumer in (app, services["monitor"]):
            assert "DATABASE_URL" not in consumer["environment"]
            assert consumer["environment"]["POSTGRES_HOST"] == "remote-db-tunnel"
            for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
                assert consumer["environment"][key] == (
                    "app" if key == "POSTGRES_DB" else "postgres"
                )
            assert "db" not in consumer["depends_on"]
            assert consumer["depends_on"]["remote-db-tunnel"]["condition"] == "service_healthy"
        assert "migrate" not in " ".join(app.get("command") or [])
    assert not (tmp_path / "identity").exists()
    assert not (tmp_path / "known_hosts").exists()


def test_client_cannot_publish_postgres(tmp_path: Path) -> None:
    environment = _project_checkout(tmp_path, True, "react-vite")
    with (tmp_path / "deploy/.env.prod").open("a") as stream:
        stream.write("POSTGRES_LOOPBACK_PORT=15432\n")
    conflict = subprocess.run(
        [
            "make",
            "-f",
            str(ROOT / "Makefile"),
            "COMMON_ENV_FILE=deploy/.env.common",
            ".prod-compose-config",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert conflict.returncode != 0
    assert "POSTGRES_LOOPBACK_PORT" in conflict.stderr


@pytest.mark.parametrize(
    ("profile", "application"),
    [
        ("react-vite", "backend"),
        ("server-rendered-django", "app"),
    ],
)
@pytest.mark.parametrize("remote", [False, True])
def test_development_monitor_uses_the_application_database(
    tmp_path: Path, profile: str, application: str, remote: bool
) -> None:
    environment = _project_checkout(tmp_path, remote, profile)
    deploy = tmp_path / "deploy"
    for path in (
        "deploy/docker-compose.dev.yml",
        "deploy/docker-compose.dev-postgres.yml",
        "profiles/server-rendered-django/compose.yml",
    ):
        shutil.copyfile(ROOT / path, tmp_path / path)
    if remote:
        shutil.copyfile(deploy / ".env.prod", deploy / ".env.dev")
    else:
        (deploy / ".env.dev").write_text("POSTGRES_HOST=db\n")
    model = subprocess.check_output(
        [
            "make",
            "-f",
            str(ROOT / "Makefile"),
            f"COMMON_ENV_FILE={deploy / '.env.common'}",
            ".dev-compose-config",
        ],
        cwd=tmp_path,
        env=environment,
        text=True,
    )
    services = json.loads(model)["services"]
    assert ("db" in services) is not remote
    host = "remote-db-tunnel" if remote else "db"
    assert "monitor_operational_integrity" in services["monitor"]["command"]
    assert "ports" not in services["monitor"]
    for name in (application, "monitor"):
        assert services[name]["environment"]["POSTGRES_HOST"] == host
        if remote:
            assert host in services[name]["depends_on"]


def test_remote_production_keeps_development_local(tmp_path: Path) -> None:
    environment = _project_checkout(tmp_path, True, "server-rendered-django")
    deploy = tmp_path / "deploy"
    compose = Path("profiles/server-rendered-django/compose.yml")
    shutil.copyfile(ROOT / compose, tmp_path / compose)
    (deploy / ".env.dev").write_text("POSTGRES_HOST=db\n")
    for env in ("prod", "dev"):
        config = subprocess.check_output(
            [
                "make",
                "-f",
                str(ROOT / "Makefile"),
                f"COMMON_ENV_FILE={deploy / '.env.common'}",
                f"{env.upper()}_ENV_FILE={deploy / f'.env.{env}'}",
                f".{env}-compose-config",
            ],
            cwd=tmp_path,
            env=environment,
            text=True,
        )
        services = json.loads(config)["services"]
        assert ("remote-db-tunnel" in services) == (env == "prod")
        if env == "dev":
            assert services["app"]["environment"]["POSTGRES_HOST"] == "db"
