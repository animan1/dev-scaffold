import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_host_ingress import (
    _production_checkout,
    _production_common,
    _prompted_prepare,
    _repo_root,
)

ROOT = _repo_root()


def _client_checkout(tmp_path: Path) -> dict[str, str]:
    if not shutil.which("docker"):
        pytest.skip("Docker CLI required for Compose configuration validation")
    _production_checkout(tmp_path)
    _production_common(tmp_path, "react-vite")
    deploy = tmp_path / "deploy"
    for name in (".env.prod.example", "setup-env.sh"):
        shutil.copyfile(ROOT / "deploy" / name, deploy / name)
    shutil.copytree(ROOT / "deploy/remote-db", deploy / "remote-db")
    return {
        **os.environ,
        "DOCKER_HOST": "unix:///nonexistent",
        "GIT_COMMON_DIR": str(ROOT / ".git"),
        "PROJECT_NAME": "dev-scaffold",
    }


@pytest.mark.parametrize(
    "missing",
    [
        None,
        "REMOTE_DB_SSH_USER",
        "REMOTE_DB_SSH_HOST",
        "REMOTE_DB_SSH_IDENTITY_FILE",
        "REMOTE_DB_SSH_KNOWN_HOSTS_FILE",
    ],
)
def test_prepare_checks_ssh_inputs_without_logging_values(
    tmp_path: Path, missing: str | None
) -> None:
    environment = _client_checkout(tmp_path)
    (tmp_path / "identity").write_text("existing identity")
    (tmp_path / "known_hosts").write_text("existing host keys")
    private = tmp_path / "deploy/.env.prod"
    private.write_text(
        "DJANGO_SECRET_KEY=example\nDJANGO_ALLOWED_HOSTS=localhost,127.0.0.1\n"
        "HOST_INGRESS=1\nLOCAL_TLS=0\nHTTP_PORT=19080\n"
        "POSTGRES_USER=app\nPOSTGRES_PASSWORD=example\nPOSTGRES_DB=app\n"
        "REMOTE_DB_TUNNEL=1\nREMOTE_DB_SSH_HOST=db.example.com\nREMOTE_DB_SSH_USER=operator\n"
        f"REMOTE_DB_SSH_IDENTITY_FILE={tmp_path}/identity\n"
        f"REMOTE_DB_SSH_KNOWN_HOSTS_FILE={tmp_path}/known_hosts\n"
    )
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
    environment = _client_checkout(tmp_path)
    private = tmp_path / "deploy/.env.prod"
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
