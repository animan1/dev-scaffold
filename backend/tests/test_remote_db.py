import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_host_ingress import _production_checkout, _production_common, _prompted_prepare

ROOT = next(
    path
    for path in (
        Path(os.environ.get("REPO_DIR", "")),
        Path(__file__).resolve().parents[2],
        Path("/workspace"),
    )
    if (path / "Makefile").is_file()
)
TUNNEL = ROOT / "deploy/remote-db"


@pytest.mark.parametrize(
    "base", ["deploy/docker-compose.dev.yml", "profiles/server-rendered-django/compose.yml"]
)
def test_remote_db_overlay_uses_existing_application_stack(base: str, tmp_path: Path) -> None:
    if not shutil.which("docker"):
        pytest.skip("Docker CLI required for Compose configuration validation")
    inputs = {
        "COMPOSE_PROJECT_NAME": "dev-scaffold",
        "HOST_UID": str(os.getuid()),
        "HOST_GID": str(os.getgid()),
        "GIT_COMMON_DIR": str(ROOT / ".git"),
        "REMOTE_DB_BUILD_CONTEXT": str(ROOT),
        "REMOTE_DB_SSH_HOST": "db.example.com",
        "REMOTE_DB_SSH_USER": "operator",
        "REMOTE_DB_SSH_IDENTITY_FILE": str(tmp_path / "identity"),
        "REMOTE_DB_SSH_KNOWN_HOSTS_FILE": str(tmp_path / "known_hosts"),
    }
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / base),
            "-f",
            str(TUNNEL / "compose.yml"),
            "config",
            "--format",
            "json",
        ],
        env={**os.environ, **inputs, "DOCKER_HOST": "unix:///nonexistent"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    tunnel = config["services"]["remote-db-tunnel"]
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


def test_remote_listener_is_loopback_only() -> None:
    assert (
        '"127.0.0.1:${REMOTE_DB_LOOPBACK_PORT:-15432}:5432"'
        in (TUNNEL / "listen.compose.yml").read_text()
    )


@pytest.mark.parametrize(
    "setting,value",
    [("SSH_HOST", "-oProxyCommand=bad"), ("REMOTE_DB_PORT", "65536"), ("SSH_USER", "")],
)
def test_tunnel_rejects_invalid_inputs_before_connecting(setting: str, value: str) -> None:
    inputs = {
        "SSH_HOST": "db.example.com",
        "SSH_USER": "operator",
        "SSH_PORT": "22",
        "REMOTE_DB_HOST": "127.0.0.1",
        "REMOTE_DB_PORT": "15432",
        "TUNNEL_PORT": "5432",
    }
    result = subprocess.run(
        ["sh", str(TUNNEL / "tunnel.sh")],
        env={**os.environ, **inputs, setting: value},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert setting in result.stderr


def test_tunnel_keeps_strict_ssh_checks() -> None:
    script = (TUNNEL / "tunnel.sh").read_text()
    for option in (
        "ExitOnForwardFailure=yes",
        "StrictHostKeyChecking=yes",
        "BatchMode=yes",
        "IdentitiesOnly=yes",
        "UserKnownHostsFile=",
    ):
        assert option in script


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
        settings += (
            "REMOTE_DB_TUNNEL=1\n"
            "REMOTE_DB_SSH_HOST=db.example.com\nREMOTE_DB_SSH_USER=operator\n"
            f"REMOTE_DB_SSH_IDENTITY_FILE={tmp_path}/identity\n"
            f"REMOTE_DB_SSH_KNOWN_HOSTS_FILE={tmp_path}/known_hosts\n"
            "DATABASE_URL=postgresql://app:example@remote-db-tunnel:5432/app\n"
        )
    (deploy / ".env.prod").write_text(settings)
    environment = {
        **os.environ,
        "DOCKER_HOST": "unix:///nonexistent",
        "REMOTE_DB_IMAGE": "sha256:" + "a" * 64,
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
        assert app["environment"]["DATABASE_URL"].endswith("@remote-db-tunnel:5432/app")
        assert app["depends_on"]["remote-db-tunnel"]["condition"] == "service_healthy"
        assert "migrate" not in " ".join(app.get("command") or [])
    assert not (tmp_path / "identity").exists()
    assert not (tmp_path / "known_hosts").exists()


def test_remote_production_keeps_development_local(tmp_path: Path) -> None:
    environment = _project_checkout(tmp_path, True, "server-rendered-django")
    deploy = tmp_path / "deploy"
    compose = Path("profiles/server-rendered-django/compose.yml")
    shutil.copyfile(ROOT / compose, tmp_path / compose)
    local = "postgresql://app:example@db:5432/app"
    (deploy / ".env.dev").write_text(f"DATABASE_URL={local}\n")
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
            assert services["app"]["environment"]["DATABASE_URL"] == local


@pytest.mark.parametrize("missing", [None, "REMOTE_DB_SSH_HOST", "REMOTE_DB_SSH_IDENTITY_FILE"])
def test_prepare_checks_compose_inputs_without_logging_values(
    tmp_path: Path, missing: str | None
) -> None:
    environment = _project_checkout(tmp_path, True, "react-vite")
    (tmp_path / "identity").write_text("existing identity")
    (tmp_path / "known_hosts").write_text("existing host keys")
    private = tmp_path / "deploy/.env.prod"
    private.write_text(
        private.read_text()
        + (f"{missing}=\n" if missing else "")
        + "DJANGO_SECRET_KEY=do-not-log-this\n"
    )
    result = subprocess.run(
        [
            "make",
            "-f",
            str(ROOT / "Makefile"),
            "COMMON_ENV_FILE=deploy/.env.common",
            "prepare-prod",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )
    output = result.stdout + result.stderr
    if missing:
        assert result.returncode != 0
        assert f"Missing or invalid required production input: {missing}" in output
    else:
        assert result.returncode == 0, output
        assert "Deployment state directory ready" in output
    assert "do-not-log-this" not in output
    assert "Invalid production configuration" not in output
    assert (tmp_path / "identity").read_text() == "existing identity"
    assert (tmp_path / "known_hosts").read_text() == "existing host keys"


@pytest.mark.parametrize("mode", ["interactive", "abort", "unattended"])
def test_fresh_remote_production_setup(tmp_path: Path, mode: str) -> None:
    environment = _project_checkout(tmp_path, True, "react-vite")
    private = tmp_path / "deploy/.env.prod"
    private.unlink()
    template = tmp_path / "deploy/.env.prod.example"
    template.write_text(template.read_text().replace("REMOTE_DB_TUNNEL=0", "REMOTE_DB_TUNNEL=1"))
    (tmp_path / "identity").write_text("existing identity")
    (tmp_path / "known_hosts").write_text("existing host keys")
    command = [
        "make",
        "-f",
        str(ROOT / "Makefile"),
        "COMMON_ENV_FILE=deploy/.env.common",
        f"PREPARE_EXAMPLE={template}",
        "prepare-prod",
    ]
    secret_url = "postgresql://operator:private-password@remote-db-tunnel:5432/remote"
    if mode == "unattended":
        result = subprocess.run(
            command,
            cwd=tmp_path,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "REMOTE_DB_SSH_HOST" in result.stderr
        return
    # The shared terminal helper execs the real Make target; no services are started.
    code, output = _prompted_prepare(
        command,
        tmp_path,
        "unused",
        environment=environment,
        extra_responses={
            b"REMOTE_DB_SSH_HOST: ": "\x03" if mode == "abort" else "-invalid\ndb.example.com",
            b"REMOTE_DB_SSH_USER: ": "operator",
            b"REMOTE_DB_SSH_IDENTITY_FILE: ": str(tmp_path / "identity"),
            b"REMOTE_DB_SSH_KNOWN_HOSTS_FILE: ": str(tmp_path / "known_hosts"),
            b"DATABASE_URL: ": secret_url,
        },
    )
    if mode == "abort":
        assert code != 0
        return
    assert code == 0, output
    assert "Deployment state directory ready" in output
    assert "Invalid REMOTE_DB_SSH_HOST" in output
    assert "private-password" not in output
    assert secret_url in private.read_text()
    assert private.stat().st_mode & 0o777 == 0o600
    original = private.read_bytes()
    rerun = subprocess.run(
        command,
        cwd=tmp_path,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert private.read_bytes() == original
