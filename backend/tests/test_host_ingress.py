from __future__ import annotations

import errno
import grp
import json
import os
import pty
import select
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_deployment_state(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEPLOYMENT_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("deployment-state")))


def _repo_root() -> Path:
    candidates = (
        Path(os.environ.get("REPO_DIR", "")),
        Path(__file__).resolve().parents[2],
        Path("/workspace"),
    )
    for candidate in candidates:
        if (candidate / "Makefile").is_file():
            return candidate
    raise FileNotFoundError("Could not find the repository root")


def _production_checkout(tmp_path: Path) -> str:
    for name in (
        "deploy/docker-compose.prod.yml",
        "deploy/docker-compose.release.yml",
        "deploy/docker-compose.host-ingress.yml",
        "profiles/server-rendered-django/release.compose.yml",
        "profiles/server-rendered-django/standalone.compose.yml",
        "profiles/immutable-backup/compose.yml",
        "profiles/immutable-backup/publication.compose.yml",
        "profiles/immutable-backup/monitor.compose.yml",
    ):
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_repo_root() / name, destination)
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=_repo_root(), text=True
    ).strip()


def _production_common(tmp_path: Path, profile: str) -> str:
    common = tmp_path / "deploy/.env.common"
    common.write_text(
        (_repo_root() / "deploy/.env.common")
        .read_text()
        .replace("SCAFFOLD_PROFILE=react-vite", f"SCAFFOLD_PROFILE={profile}")
        .replace("SCAFFOLD_BACKUP_PROFILE=immutable-backup", "SCAFFOLD_BACKUP_PROFILE=none")
    )
    return f"COMMON_ENV_FILE={common}"


def _send_prompt_responses(terminal: int, output: bytes, responses: dict[bytes, str]) -> None:
    for prompt, response in tuple(responses.items()):
        if prompt in output:
            os.write(terminal, (response + "\n").encode())
            del responses[prompt]


def _prompted_prepare(
    command: list[str],
    directory: Path,
    value: str,
    redirect_input: bool = False,
    backup_path: str | None = None,
    publication_path: str | None = None,
    extra_responses: dict[bytes, str] | None = None,
    environment: dict[str, str] | None = None,
) -> tuple[int, str]:
    process, terminal = pty.fork()
    if process == 0:
        os.chdir(directory)
        if redirect_input:
            with open(os.devnull) as empty:
                os.dup2(empty.fileno(), 0)
        os.execvpe(command[0], command, environment if environment is not None else os.environ)
    output = b""
    responses = {b"BACKUP_PASSWORD: ": value}
    responses[b"HOST_INGRESS (0 or 1) [1]: "] = "1"
    responses[b"HTTP port (HTTP_PORT) [18080]: "] = "19080"
    responses[b"BACKUP_PUBLICATION_PATH"] = (
        publication_path if publication_path is not None else str(directory / "publication")
    )
    if backup_path is not None:
        responses[b"BACKUP_LOCAL_PATH"] = backup_path
    responses.update(extra_responses or {})
    ownership_cancelled = False
    try:
        while True:
            if not select.select([terminal], [], [], 20)[0]:
                os.kill(process, signal.SIGKILL)
                os.waitpid(process, 0)
                pytest.fail("Preparation did not finish its terminal prompt")
            try:
                chunk = os.read(terminal, 65536)
            except OSError as error:
                if error.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            output += chunk
            _send_prompt_responses(terminal, output, responses)
            if b"+ sudo " in output and not ownership_cancelled:
                os.write(terminal, b"\x03")
                ownership_cancelled = True
        _, status = os.waitpid(process, 0)
    finally:
        os.close(terminal)
    return os.waitstatus_to_exitcode(status), output.decode(errors="replace")


@pytest.mark.parametrize("use_home", [False, True])
def test_directory_prompt_tab_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_home: bool
) -> None:
    pytest.importorskip("readline")
    directory = tmp_path / "host backups"
    directory.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(_repo_root() / "scripts"))
    command = [
        sys.executable,
        "-c",
        "import runpy, sys; print(runpy.run_path(sys.argv[1])['read_backup_path']('BACKUP_LOCAL_PATH'))",
        str(_repo_root() / "scripts/validate_prod_config.py"),
    ]
    prefix = "~/host back" if use_home else str(tmp_path / "host back")
    status, output = _prompted_prepare(command, tmp_path, "", backup_path=prefix + "\t")
    assert status == 0, output
    assert output.splitlines()[-1].rstrip("/") == str(directory)


def test_host_ingress_origin_is_loopback_http_only() -> None:
    compose = (_repo_root() / "deploy/docker-compose.host-ingress.yml").read_text()
    nginx = (_repo_root() / "deploy/nginx/default.host-ingress.conf").read_text()

    assert '"127.0.0.1:${HTTP_PORT:-18080}:80"' in compose
    assert "/etc/nginx/certs" not in compose
    assert "listen 80;" in nginx
    assert "listen 443" not in nginx
    assert "ssl_certificate" not in nginx


def test_application_tls_redirect_uses_the_configured_https_port() -> None:
    nginx = (_repo_root() / "deploy/nginx/default.prod.conf").read_text()
    assert "return 301 https://$host:${HTTPS_PORT}$request_uri;" in nginx


def test_react_standalone_tls_routes_admin_to_django() -> None:
    nginx = (_repo_root() / "deploy/nginx/default.prod.conf").read_text()
    routes = nginx.split("location ~ ^/(api|admin)/ {", 1)[1].split("}", 1)[0]
    assert "proxy_pass http://backend:8000;" in routes
    assert "proxy_set_header Host $http_host;" in routes
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in routes


def test_host_ingress_templates_only_the_selected_backend() -> None:
    compose = (_repo_root() / "deploy/docker-compose.host-ingress.yml").read_text()
    nginx = (_repo_root() / "deploy/nginx/default.host-ingress.conf").read_text()

    assert "${BACKEND_HOST:-backend}" in compose
    assert 'NGINX_ENVSUBST_FILTER: "^BACKEND_HOST$"' in compose
    assert "/etc/nginx/templates/default.conf.template:ro" in compose
    assert nginx.count("proxy_pass http://${BACKEND_HOST}:8000;") == 2
    assert "$host" in nginx
    assert "$trusted_forwarded_proto" in nginx


def test_host_ingress_routes_django_admin_without_capturing_frontend_routes() -> None:
    nginx = (_repo_root() / "deploy/nginx/default.host-ingress.conf").read_text()

    assert "location = /admin {" in nginx
    assert "absolute_redirect off;" in nginx
    assert "return 301 /admin/;" in nginx
    assert "location /admin/ {" in nginx
    assert "location /api/ {" in nginx
    assert "location /static/ {" in nginx
    assert "location /assets/ {" in nginx
    assert "location / {" in nginx


def test_host_ingress_normalizes_forwarding_headers_at_the_proxy_boundary() -> None:
    nginx = (_repo_root() / "deploy/nginx/default.host-ingress.conf").read_text()

    assert "map $http_x_forwarded_proto $trusted_forwarded_proto" in nginx
    assert "proxy_set_header X-Forwarded-Host $host;" in nginx
    assert "proxy_set_header X-Forwarded-For $trusted_forwarded_for;" in nginx
    assert "proxy_set_header X-Forwarded-Proto $trusted_forwarded_proto;" in nginx


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs the Docker Compose client")
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_local_tls_preparation_requires_opt_in_and_covers_browser_hosts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
) -> None:
    monkeypatch.setenv("SCAFFOLD_PROFILE", "server-rendered-django")
    revision = _production_checkout(tmp_path)
    private_env = tmp_path / "deploy/.env.prod"
    existing = (
        "DJANGO_SECRET_KEY=existing-private-configuration\n"
        "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,tenant.example\nPOSTGRES_USER=app\n"
        "POSTGRES_PASSWORD=existing-password\nPOSTGRES_DB=app\n"
    )
    private_env.write_text(existing)
    command = [
        "make",
        "--no-print-directory",
        "-f",
        str(_repo_root() / "Makefile"),
        _production_common(tmp_path, profile),
        f"SCAFFOLD_PROFILE={profile}",
        f"RELEASE_REVISION={revision}",
        "SCAFFOLD_BACKUP_PROFILE=none",
        "DOCKER_HOST=unix:///nonexistent",
        "HOST_INGRESS=0",
        "HOST_INGRESS_HOST=tenant.example",
        "prepare-prod",
    ]
    rejected = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert rejected.returncode != 0
    assert not (tmp_path / "deploy/nginx/certs/server.key").exists()
    saved = existing + "\nHOST_INGRESS=0\n\nLOCAL_TLS=0\n\nHTTP_PORT=18080\n"
    assert private_env.read_text() == saved, rejected.stderr
    saved = saved.replace("LOCAL_TLS=0", "LOCAL_TLS=1")
    private_env.write_text(saved)
    command.remove("HOST_INGRESS=0")
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    state = Path(os.environ["XDG_STATE_HOME"]) / "dev-scaffold" / tmp_path.name / "prod"
    saved += f'\nDEPLOYMENT_STATE_PATH="{state.resolve()}"\n'
    saved += f"\nCOMPOSE_PROJECT_NAME={tmp_path.name}-prod\n\nAPPLICATION_SOURCE=release\n\nREQUIRE_RELEASE_VALIDATION=1\n"
    assert state.is_dir()
    assert state.stat().st_mode & 0o777 == 0o700
    (state / "existing-record").write_text("preserve")
    certificate = tmp_path / "deploy/nginx/certs/server.crt"
    inspected = subprocess.run(
        [
            "openssl",
            "x509",
            "-in",
            str(certificate),
            "-noout",
            "-ext",
            "subjectAltName",
            "-checkend",
            "86400",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "DNS:localhost" in inspected.stdout
    assert "IP Address:127.0.0.1" in inspected.stdout
    assert "DNS:tenant.example" in inspected.stdout
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    assert (state / "existing-record").read_text() == "preserve"
    invalid_state = tmp_path / "state"
    saved += f"\nDEPLOYMENT_STATE_DIR={invalid_state}\n"
    private_env.write_text(saved)
    rejected = subprocess.run(
        command,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert "DEPLOYMENT_STATE_DIR must be absolute and outside the checkout" in rejected.stderr
    assert not invalid_state.exists()
    assert private_env.read_text() == saved
    assert private_env.stat().st_mode & 0o077 == 0
    assert (tmp_path / "deploy/nginx/certs/server.key").stat().st_mode & 0o077 == 0


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs the Docker Compose client")
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_prepare_prod_generates_private_inputs_and_revalidates_without_overwriting(
    tmp_path: Path,
    profile: str,
) -> None:
    revision = _production_checkout(tmp_path)
    command = [
        "make",
        "--no-print-directory",
        "-f",
        str(_repo_root() / "Makefile"),
        _production_common(tmp_path, profile),
        f"SCAFFOLD_PROFILE={profile}",
        f"RELEASE_REVISION={revision}",
        "SCAFFOLD_BACKUP_PROFILE=none",
        "DOCKER_HOST=unix:///nonexistent",
        "prepare-prod",
    ]
    prepared = subprocess.run(command, cwd=tmp_path, capture_output=True)
    assert prepared.returncode == 0, prepared.stderr.decode()
    private_env = tmp_path / "deploy/.env.prod"
    original = private_env.read_bytes()
    assert f"COMPOSE_PROJECT_NAME={tmp_path.name}-prod\n".encode() in original
    assert b"APPLICATION_SOURCE=release\n" in original
    assert b"REQUIRE_RELEASE_VALIDATION=1\n" in original
    assert private_env.stat().st_mode & 0o077 == 0
    assert not (tmp_path / "deploy/nginx/certs").exists()
    assert not (tmp_path / "deploy/releases").exists()
    legacy = (
        original.replace(b"VERIFY_ROUTE=https\n", b"")
        .replace(b"HTTPS_PORT=18443", b"HTTPS_PORT=9443")
        .replace(b"HTTPS_CA=\n", b"HTTPS_CA=~/local-ca.crt\n")
    )
    private_env.write_bytes(legacy)
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    original = private_env.read_bytes()
    assert b'VERIFY_ROUTE="https"' in original
    assert b"HTTPS_CA=~/local-ca.crt" in original
    assert b"HTTPS_PORT=9443" in original
    mismatch = subprocess.run(
        [*command, "HOST_INGRESS_HOST=unaccepted.example"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert mismatch.returncode != 0
    assert "not accepted by DJANGO_ALLOWED_HOSTS" in mismatch.stderr
    assert private_env.read_bytes() == original
    private_env.chmod(0o644)
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    assert private_env.read_bytes() == original
    assert private_env.stat().st_mode & 0o077 == 0
    incomplete = b"\n".join(
        line for line in original.split(b"\n") if not line.startswith(b"DJANGO_SECRET_KEY=")
    )
    private_env.write_bytes(incomplete)
    rejected = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert rejected.returncode != 0
    assert "Missing required production input: DJANGO_SECRET_KEY" in rejected.stderr
    assert "POSTGRES_PASSWORD=" not in rejected.stdout + rejected.stderr
    assert private_env.read_bytes() == incomplete
    private_env.write_bytes(original + b"\nDATABASE_URL=postgresql://app:wrong@db/app\n")
    mismatched = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert mismatched.returncode != 0
    assert "Remove DATABASE_URL" in mismatched.stderr
    private_env.write_text('DJANGO_SECRET_KEY="private-value-with-unclosed-quote\n')
    malformed = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert malformed.returncode != 0
    assert "private-value-with-unclosed-quote" not in malformed.stdout + malformed.stderr


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs the Docker Compose client")
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_preparation_prompts_for_missing_backup_key_and_preserves_it_on_repeat(
    tmp_path: Path,
    profile: str,
) -> None:
    revision = _production_checkout(tmp_path)
    command = [
        "make",
        "--no-print-directory",
        "-f",
        str(_repo_root() / "Makefile"),
        f"SCAFFOLD_PROFILE={profile}",
        "PROJECT_NAME=dev-scaffold",
        f"RELEASE_REVISION={revision}",
        f"RELEASE_BACKUP_IMAGE=local/dev-scaffold-backup:{revision}",
        f"BACKUP_LOCAL_PATH={tmp_path}/repository",
        f"BACKUP_PUBLICATION_PATH={tmp_path}/publication",
        f"BACKUP_GROUP={grp.getgrgid(os.getgid()).gr_name}",
        f"BACKUP_RUNTIME_GID={os.getgid()}",
        "DOCKER_HOST=unix:///nonexistent",
        "prepare-prod",
    ]
    missing = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert missing.returncode != 0
    assert "Missing required backup input: BACKUP_PASSWORD" in missing.stderr
    assert "Traceback" not in missing.stderr
    assert not (tmp_path / "publication").exists()
    assert not (tmp_path / "repository").exists()
    private_env = tmp_path / "deploy/.env.prod"
    original = private_env.read_bytes()
    redirected_status, redirected_output = _prompted_prepare(
        command,
        tmp_path,
        "unused",
        redirect_input=True,
    )
    assert redirected_status != 0
    assert "Missing required backup input: BACKUP_PASSWORD" in redirected_output
    assert "BACKUP_PASSWORD: " not in redirected_output
    assert private_env.read_bytes() == original
    supplied = subprocess.run(
        [*command, "BACKUP_PASSWORD=environment-supplied-key"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert supplied.returncode == 0 or "host ownership privileges" in supplied.stderr
    assert private_env.read_bytes() == original
    assert "environment-supplied-key" not in supplied.stdout + supplied.stderr
    empty_status, empty_output = _prompted_prepare(command, tmp_path, "")
    assert empty_status == 0, empty_output
    assert "HTTP_PORT=19080" in private_env.read_text()
    generated = private_env.read_text().split("BACKUP_PASSWORD=", 1)[1].strip().strip('"')
    assert len(generated) >= 64
    assert generated not in empty_output
    generated_file = private_env.read_bytes()
    repeat_generated = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert repeat_generated.returncode == 0
    assert private_env.read_bytes() == generated_file
    # No worker has run; reset this isolated input file to exercise supplied keys.
    private_env.write_bytes(original)
    key = "review-$TOKEN#'\"\\ key\\"
    status, output = _prompted_prepare(command, tmp_path, key)
    assert status == 0 or any(
        message in output for message in ("host ownership privileges", "+ sudo ")
    ), output
    assert output.count("BACKUP_PASSWORD: ") == 1
    assert key not in output
    assert private_env.read_bytes().startswith(original)
    assert private_env.stat().st_mode & 0o077 == 0
    configured = private_env.read_bytes()
    ready = subprocess.run(
        command,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert ready.returncode == 0 or "host ownership privileges" in ready.stderr
    assert "BACKUP_PASSWORD: " not in ready.stdout + ready.stderr
    assert key not in ready.stdout + ready.stderr
    assert private_env.read_bytes() == configured
    base = (
        "deploy/docker-compose.prod.yml"
        if profile == "react-vite"
        else ("profiles/server-rendered-django/release.compose.yml")
    )
    rendered = subprocess.run(
        [
            "docker",
            "compose",
            "--project-directory",
            ".",
            "-f",
            base,
            "-f",
            "profiles/immutable-backup/compose.yml",
            "-f",
            "profiles/immutable-backup/publication.compose.yml",
            "--env-file",
            str(private_env),
            "config",
            "--environment",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "PROD_ENV_FILE": str(private_env),
            "COMPOSE_PROJECT_NAME": "dev-scaffold",
            "RELEASE_BACKUP_IMAGE": f"local/dev-scaffold-backup:{revision}",
            "BACKUP_LOCAL_PATH": str(tmp_path / "repository"),
            "BACKUP_PUBLICATION_PATH": str(tmp_path / "publication"),
            "BACKUP_DATABASE_BACKEND": "postgresql",
            "BACKUP_PUBLICATION_REPOSITORY": "/publication",
            "BACKUP_RUNTIME_GID": str(os.getgid()),
            "RELEASE_BACKEND_IMAGE": f"local/dev-scaffold-backend:{revision}",
            "RELEASE_WEB_IMAGE": f"local/dev-scaffold-web:{revision}",
            "DOCKER_HOST": "unix:///nonexistent",
        },
    )
    resolved = dict(line.split("=", 1) for line in rendered.stdout.splitlines() if "=" in line)
    assert resolved["BACKUP_PASSWORD"] == key
    directory = tmp_path / "repository"
    if directory.exists():
        assert directory.stat().st_uid == os.getuid()
        assert directory.stat().st_mode & 0o7777 == 0o2770
        directory.rmdir()
    assert not (tmp_path / "rclone").exists()


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs the Docker Compose client")
def test_preparation_prompts_only_for_publication_directory_and_reuses_selection(
    tmp_path: Path,
) -> None:
    revision = _production_checkout(tmp_path)
    directory = tmp_path / "host backups $literal"
    directory.mkdir()
    sentinel = directory / "existing-data"
    sentinel.write_text("preserve")
    command = [
        "make",
        "--no-print-directory",
        "-f",
        str(_repo_root() / "Makefile"),
        f"RELEASE_REVISION={revision}",
        f"BACKUP_GROUP={grp.getgrgid(os.getgid()).gr_name}",
        "DOCKER_HOST=unix:///nonexistent",
        "prepare-prod",
    ]
    missing = subprocess.run(
        command, cwd=tmp_path, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    assert missing.returncode != 0
    assert "Missing required backup input: BACKUP_PUBLICATION_PATH" in missing.stderr
    assert not (tmp_path / "deploy/backups").exists()

    status, output = _prompted_prepare(
        command, tmp_path, "test-only", publication_path=str(directory)[:-4] + "\t"
    )
    assert status == 0, output
    assert output.count("BACKUP_PUBLICATION_PATH [") == 1
    assert "BACKUP_LOCAL_PATH" not in output
    assert "sudo" not in output
    private_env = tmp_path / "deploy/.env.prod"
    configured = private_env.read_bytes()
    repeated = subprocess.run(
        command, cwd=tmp_path, capture_output=True, text=True, stdin=subprocess.DEVNULL
    )
    assert repeated.returncode == 0, repeated.stderr
    assert "BACKUP_PUBLICATION_PATH [" not in repeated.stdout + repeated.stderr
    assert "BACKUP_LOCAL_PATH" not in private_env.read_text()
    assert private_env.read_bytes() == configured
    assert directory.stat().st_uid == os.getuid()
    assert directory.stat().st_gid == os.getgid()
    assert directory.stat().st_mode & 0o7777 == 0o2770
    assert sentinel.read_text() == "preserve"
    assert not (tmp_path / "deploy/backups").exists()

    resolved = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "deploy/docker-compose.prod.yml",
            "-f",
            "profiles/immutable-backup/compose.yml",
            "-f",
            "profiles/immutable-backup/publication.compose.yml",
            "--env-file",
            str(private_env),
            "config",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "PROD_ENV_FILE": str(private_env),
            "COMPOSE_PROJECT_NAME": "dev-scaffold",
            "RELEASE_BACKUP_IMAGE": f"local/dev-scaffold-backup:{revision}",
            "BACKUP_DATABASE_BACKEND": "postgresql",
            "BACKUP_PUBLICATION_REPOSITORY": "/publication",
            "DOCKER_HOST": "unix:///nonexistent",
        },
    )
    model = json.loads(resolved.stdout)
    for service in ("backup", "backup-init"):
        working = next(
            m for m in model["services"][service]["volumes"] if m["target"] == "/backups"
        )
        assert working["type"] == "volume"
        assert working["source"] == "backup_working"
    assert model["volumes"]["backup_working"]["name"] == "dev-scaffold_backup_working"


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs the Docker Compose client")
def test_preparation_accepts_suggested_host_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = _production_checkout(tmp_path)
    monkeypatch.setenv(
        "DOCKER_CONFIG", os.environ.get("DOCKER_CONFIG", str(Path.home() / ".docker"))
    )
    monkeypatch.setenv("HOME", str(tmp_path / "operator-home"))
    command = [
        "make",
        "--no-print-directory",
        "-f",
        str(_repo_root() / "Makefile"),
        f"RELEASE_REVISION={revision}",
        f"BACKUP_GROUP={grp.getgrgid(os.getgid()).gr_name}",
        "DOCKER_HOST=unix:///nonexistent",
        "prepare-prod",
    ]
    suggested = tmp_path / "operator-home/.local/share" / tmp_path.name / "backups-publication"
    assert not suggested.exists()
    status, output = _prompted_prepare(command, tmp_path, "test-only", publication_path="")
    assert status == 0, output
    assert f"BACKUP_PUBLICATION_PATH [{suggested}]: " in output
    assert "BACKUP_LOCAL_PATH" not in output
    assert suggested.stat().st_uid == os.getuid()
    assert suggested.stat().st_mode & 0o7777 == 0o2770
    assert not (tmp_path / "deploy/backups").exists()


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs the Docker Compose client")
@pytest.mark.parametrize("destination", ["same", "child", "parent"])
def test_publication_paths_are_rejected_before_storage_changes(
    tmp_path: Path, destination: str
) -> None:
    revision = _production_checkout(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    marker = source / "existing-data"
    marker.write_text("preserve")
    original = source.stat()
    publication = {"same": source, "child": source / "publication", "parent": tmp_path}[destination]
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "-f",
            str(_repo_root() / "Makefile"),
            f"RELEASE_REVISION={revision}",
            f"BACKUP_LOCAL_PATH={source}",
            f"BACKUP_PUBLICATION_PATH={publication}",
            "DOCKER_HOST=unix:///nonexistent",
            "prepare-prod",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode != 0
    assert "separate, non-nested directories" in result.stderr
    assert source.stat().st_mode == original.st_mode
    assert (source.stat().st_uid, source.stat().st_gid) == (original.st_uid, original.st_gid)
    assert marker.read_text() == "preserve"
    assert not (source / "publication").exists()


@pytest.mark.parametrize(
    "database_url,accepted",
    [
        (None, True),
        ("postgresql://app:wrong@db/app", False),
        ("postgresql://app:private-password@db:invalid/app", False),
    ],
)
@pytest.mark.parametrize("application_service", ["backend", "app"])
def test_production_input_validation_checks_resolved_credentials_without_leaking_values(
    database_url: str | None,
    accepted: bool,
    application_service: str,
) -> None:
    environment = {
        "DJANGO_SECRET_KEY": "private-key",
        "DJANGO_ALLOWED_HOSTS": "localhost",
        "POSTGRES_USER": "app",
        "POSTGRES_PASSWORD": "private-password",
        "POSTGRES_DB": "app",
        "POSTGRES_HOST": "db",
        **({"DATABASE_URL": database_url} if database_url is not None else {}),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,runpy,sys; runpy.run_path(sys.argv[1])['validate'](json.load(sys.stdin),sys.argv[2],interactive=False)",
            str(_repo_root() / "scripts/validate_prod_config.py"),
            application_service,
        ],
        input=json.dumps(
            {
                "services": {
                    name: {"environment": environment} for name in (application_service, "db")
                }
            }
        ),
        cwd=_repo_root() / "scripts",
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is accepted
    assert "private-password" not in result.stdout + result.stderr
    assert "private-key" not in result.stdout + result.stderr


@pytest.mark.parametrize(("address", "valid"), [("127.0.0.1", True), ("0.0.0.0", False)])
@pytest.mark.parametrize(
    ("application", "origin"),
    [("backend", "nginx"), ("app", "web")],
)
def test_host_ingress_only_validation_checks_all_origin_bindings(
    address: str, valid: bool, application: str, origin: str
) -> None:
    config = {
        "services": {
            application: {"environment": {"DJANGO_ALLOWED_HOSTS": "127.0.0.1"}},
            origin: {
                "ports": [
                    {"host_ip": "127.0.0.1", "published": "18080"},
                    {"host_ip": address, "published": "18081"},
                ],
            },
        },
    }
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,runpy,sys; config=json.load(sys.stdin); runpy.run_path(sys.argv[1])['validate_ingress'](config,config['services'][sys.argv[2]]['environment'],public_host='127.0.0.1')",
            str(_repo_root() / "scripts/validate_prod_config.py"),
            application,
        ],
        cwd=_repo_root() / "scripts",
        input=json.dumps(config),
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is valid
    if not valid:
        assert "Host-ingress origin requires loopback TCP port bindings" in result.stderr


@pytest.mark.parametrize(("host_ingress", "valid_tls"), [("0", False), ("0", True), ("1", False)])
def test_tls_preflight_reads_release_ingress_setting(
    tmp_path: Path, host_ingress: str, valid_tls: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repo_root()
    private = tmp_path / "prod.env"
    private.write_text(f"HOST_INGRESS={host_ingress}\n")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    image = "sha256:" + "a" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={revision}\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\n"
    )
    docker = tmp_path / "docker"
    docker.write_text(f"#!/bin/sh\necho linux/arm64 {image}\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_DEFAULT_PLATFORM", "linux/arm64")
    certificates = tmp_path / "certs"
    if valid_tls:
        certificates.mkdir()
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-nodes",
                "-newkey",
                "rsa:2048",
                "-keyout",
                str(certificates / "server.key"),
                "-out",
                str(certificates / "server.crt"),
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
            ],
            check=True,
            capture_output=True,
        )
    services: dict[str, dict[str, object]] = {
        "backend": {
            "image": image,
            "environment": {
                "RELEASE_REVISION": revision,
                "DJANGO_SECRET_KEY": "test",
                "DJANGO_ALLOWED_HOSTS": "127.0.0.1",
                "POSTGRES_HOST": "db",
                "POSTGRES_USER": "app",
                "POSTGRES_PASSWORD": "app",
                "POSTGRES_DB": "app",
            },
        },
        "db": {
            "image": image,
            "environment": {
                "POSTGRES_USER": "app",
                "POSTGRES_PASSWORD": "app",
                "POSTGRES_DB": "app",
            },
        },
        "nginx": {"image": image, "ports": [{"host_ip": "127.0.0.1", "published": "18080"}]},
    }
    if host_ingress == "0":
        services["nginx"]["volumes"] = [
            {"type": "bind", "source": str(certificates), "target": "/etc/nginx/certs"}
        ]
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/check_release_images.py"),
            "--manifest",
            str(manifest),
            "--profile",
            "react-vite",
            "--deployment-services",
            "backend",
            "nginx",
            "--validate-config",
            str(root / "deploy/.env.common"),
            str(private),
        ],
        cwd=root,
        input=json.dumps({"services": services, "x-padding": " " * (1024 * 1024)}),
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (host_ingress == "1" or valid_tls)
    if host_ingress == "0" and not valid_tls:
        assert f"Invalid TLS inputs in {certificates}" in result.stderr
