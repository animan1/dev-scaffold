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
    profile = "react-vite" if base.startswith("deploy/") else "server-rendered-django"
    inputs = {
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
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / base),
            "-f",
            str(TUNNEL / "compose.yml"),
            "-f",
            str(TUNNEL / f"{profile}.compose.yml"),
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
            assert (
                consumer["environment"]["DATABASE_URL"] == "postgresql://remote-db-tunnel:5432/app"
            )
            assert consumer["environment"]["PGUSER"] == "postgres"
            assert consumer["environment"]["PGPASSWORD"] == "postgres"
            assert "db" not in consumer["depends_on"]
            assert consumer["depends_on"]["remote-db-tunnel"]["condition"] == "service_healthy"
        assert "migrate" not in " ".join(app.get("command") or [])
    assert not (tmp_path / "identity").exists()
    assert not (tmp_path / "known_hosts").exists()


def test_remote_db_maintenance_stays_on_database_host(tmp_path: Path) -> None:
    environment = _project_checkout(tmp_path, True, "react-vite")
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    private = tmp_path / "deploy/.env.prod"
    with private.open("a") as stream:
        stream.write(
            f"COMPOSE_PROJECT_NAME=client-prod\nDEPLOYMENT_STATE_PATH={state}\n"
            "APPLICATION_SOURCE=release\nREQUIRE_RELEASE_VALIDATION=0\n"
        )
    image = environment["REMOTE_DB_IMAGE"]
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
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
        "DATABASE_URL": "postgresql://remote-db-tunnel:5432/app",
        "PGUSER": "app",
        "PGPASSWORD": "fake",
    }
    services["nginx"]["ports"] = [{"host_ip": "127.0.0.1", "published": "19080"}]
    environment.update(
        PATH=f"{tmp_path}:{environment['PATH']}",
        LOG=str(calls),
        MODEL=json.dumps({"services": services}),
    )
    command = ["make", f"PROD_ENV_FILE={private}", f"RELEASE_FILE={manifest}"]
    for target in ("migrate-prod", "backup-prod", "restore-prod", "up-prod-backup", "up-prod-db"):
        result = subprocess.run(
            [*command, target, "BACKUP_SNAPSHOT=abcdef01", "CONFIRM=restore-prod"],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "on the database host" in result.stderr
    assert not calls.exists()
    result = subprocess.run(
        [*command, "up-prod"], cwd=ROOT, env=environment, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    log = calls.read_text()
    assert "up -d --wait --no-build --pull never remote-db-tunnel" in log
    assert "app.manage check" in log
    assert "migrate" not in log
    assert "backup once" not in log


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_database_host_publishes_only_on_loopback(tmp_path: Path, profile: str) -> None:
    environment = _project_checkout(tmp_path, False, profile)
    private = tmp_path / "deploy/.env.prod"
    with private.open("a") as stream:
        stream.write("REMOTE_DB_LOOPBACK_PORT=16432\n")
    command = [
        "make",
        "-f",
        str(ROOT / "Makefile"),
        "COMMON_ENV_FILE=deploy/.env.common",
        ".prod-compose-config",
    ]
    model = json.loads(subprocess.check_output(command, cwd=tmp_path, env=environment, text=True))
    services = model["services"]
    assert "remote-db-tunnel" not in services
    (port,) = services["db"]["ports"]
    assert port["host_ip"] == "127.0.0.1"
    assert int(port["published"]) == 16432
    assert port["target"] == 5432
    with private.open("a") as stream:
        stream.write("REMOTE_DB_TUNNEL=1\n")
    conflict = subprocess.run(
        command, cwd=tmp_path, env=environment, capture_output=True, text=True
    )
    assert conflict.returncode != 0
    assert "REMOTE_DB_LOOPBACK_PORT" in conflict.stderr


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


@pytest.mark.parametrize(
    "missing",
    [None, "REMOTE_DB_SSH_HOST", "REMOTE_DB_SSH_IDENTITY_FILE", "REMOTE_DB_SSH_KNOWN_HOSTS_FILE"],
)
def test_prepare_checks_compose_inputs_without_logging_values(
    tmp_path: Path, missing: str | None
) -> None:
    environment = _project_checkout(tmp_path, True, "react-vite")
    (tmp_path / "identity").write_text("existing identity")
    (tmp_path / "known_hosts").write_text("existing host keys")
    private = tmp_path / "deploy/.env.prod"
    with private.open("a") as stream:
        if missing:
            value = tmp_path / "identity" if missing == "REMOTE_DB_SSH_KNOWN_HOSTS_FILE" else ""
            stream.write(f"{missing}={value}\n")
        stream.write("DJANGO_SECRET_KEY=do-not-log-this\n")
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
    del environment["REMOTE_DB_IMAGE"]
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
    environment["POSTGRES_PASSWORD"] = "private-password"
    ssh = tmp_path / "ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        '[ "$1" = -G ] || exit 1\n'
        f'echo "identityfile {tmp_path}/identity"\n'
        f'echo "userknownhostsfile {tmp_path}/known_hosts"\n'
    )
    ssh.chmod(0o755)
    environment["PATH"] = f"{tmp_path}:{environment['PATH']}"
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
            f"REMOTE_DB_SSH_IDENTITY_FILE [{tmp_path}/identity]: ".encode(): "",
            f"REMOTE_DB_SSH_KNOWN_HOSTS_FILE [{tmp_path}/known_hosts]: ".encode(): "",
        },
    )
    if mode == "abort":
        assert code != 0
        return
    assert code == 0, output
    assert "Deployment state directory ready" in output
    assert "Invalid REMOTE_DB_SSH_HOST" in output
    assert "private-password" not in output
    assert "DATABASE_URL: " not in output
    assert "POSTGRES_PASSWORD=private-password" in private.read_text()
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
