from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
from compose_test_settings import compose_test_settings, read_compose_model


def _repository_root() -> Path:
    configured_root = os.getenv("REPO_DIR")
    if configured_root is not None:
        return Path(configured_root)
    return Path(__file__).resolve().parents[2]


def _make(profile: str, *arguments: str) -> str:
    with compose_test_settings(
        _repository_root(), f"SCAFFOLD_PROFILE={profile}", *arguments
    ) as configured:
        result = subprocess.run(
            ["make", "--no-print-directory", f"SCAFFOLD_PROFILE={profile}", *configured],
            cwd=_repository_root(),
            check=True,
            capture_output=True,
            text=True,
        )
    return result.stdout


def _compose_arguments(common: Path, private: Path, *, development: bool = False) -> str:
    return subprocess.check_output(
        [
            "python3",
            "scripts/compose_files.py",
            "--common-env-file",
            str(common),
            "--env-file",
            str(private),
            "--compose-arguments",
            *(["--dev"] if development else []),
        ],
        cwd=_repository_root(),
        text=True,
    ).strip()


@pytest.mark.parametrize(
    ("profile", "standalone"),
    [
        ("react-vite", "deploy/docker-compose.release.yml"),
        ("server-rendered-django", "profiles/server-rendered-django/standalone.compose.yml"),
    ],
)
def test_release_file_selection_reads_each_environment(
    tmp_path: Path, profile: str, standalone: str
) -> None:
    fixture = tmp_path / "ephemeral.env"
    fixture.write_text(
        f"HOST_INGRESS=0\nMONITORING=1\nPROD_ENV_FILE={fixture}\n"
        "POSTGRES_HOST=db\nHTTP_PORT=28082\n"
    )
    private = tmp_path / "prod.env"
    private.write_text("HOST_INGRESS=1\n")
    common = tmp_path / "common.env"
    common.write_text(f"SCAFFOLD_PROFILE={profile}\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n")
    ephemeral = _compose_arguments(common, fixture)
    dev = _compose_arguments(common, tmp_path / "dev.env", development=True)
    prod = _compose_arguments(common, private)
    assert standalone in ephemeral
    assert ("deploy/docker-compose.host-ingress.yml" in prod) == (profile == "react-vite")
    assert "deploy/docker-compose.host-ingress.yml" not in ephemeral
    if profile == "server-rendered-django":
        assert standalone not in prod
    monitoring = "deploy/docker-compose.external-monitoring.yml"
    assert (monitoring in ephemeral) == (profile == "react-vite")
    assert ("--profile monitoring" in ephemeral) == (profile == "react-vite")
    assert monitoring not in prod
    assert str(fixture) not in prod
    assert "docker-compose.dev-postgres.yml" not in dev
    assert "28082" not in dev + prod


def test_react_release_path_remains_selected_by_the_react_profile(tmp_path: Path) -> None:
    fixture = tmp_path / "ephemeral.env"
    fixture.write_text("HOST_INGRESS=0\nSCAFFOLD_PROFILE=react-vite\n")
    env_file = f"EPHEMERAL_ENV_FILE={fixture}"
    build = _make("react-vite", "--dry-run", "build")
    verify = _make("react-vite", "--dry-run", "up-ephemeral", "verify-ephemeral", env_file)
    integration = _make("react-vite", "--dry-run", "integration-test-ephemeral", env_file)
    logs = _make("react-vite", "--dry-run", "logs-ephemeral", env_file)

    assert 'backend/Dockerfile" --target prod' in build
    assert 'docker build -f "$context/deploy/nginx/Dockerfile"' in build
    assert "profiles/server-rendered-django" not in build
    assert "scripts/up.py" in verify
    assert "--manifest" in verify
    assert "scripts/integration_test.py" in integration
    assert str(fixture) in integration
    assert "--compose" not in integration
    assert "scripts/logs.py" in logs


@pytest.mark.parametrize(
    ("profile", "dev_file", "prod_file", "standalone_file"),
    [
        (
            "react-vite",
            "deploy/docker-compose.dev.yml",
            "deploy/docker-compose.prod.yml",
            "deploy/docker-compose.release.yml",
        ),
        (
            "server-rendered-django",
            "profiles/server-rendered-django/compose.yml",
            "profiles/server-rendered-django/release.compose.yml",
            "profiles/server-rendered-django/standalone.compose.yml",
        ),
    ],
)
def test_compose_resolution_keeps_profile_files_and_backup_overlay_order(
    tmp_path: Path, profile: str, dev_file: str, prod_file: str, standalone_file: str
) -> None:
    env_file = tmp_path / ".env.dev"
    env_file.write_text("DEV_COMPOSE_PROFILES=--profile backup\n")
    prod_file_env = tmp_path / ".env.prod"
    ephemeral_file_env = tmp_path / ".env.ephemeral"
    for release_env in (prod_file_env, ephemeral_file_env):
        release_env.write_text("HOST_INGRESS=0\n")
    common = tmp_path / "common.env"
    common.write_text(f"SCAFFOLD_PROFILE={profile}\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n")
    commands = (
        _compose_arguments(common, env_file, development=True),
        _compose_arguments(common, prod_file_env),
        _compose_arguments(common, ephemeral_file_env),
    )
    dev, prod, ephemeral = (re.findall(r"(?:^| )-f (\S+)", command) for command in commands)
    backup = [
        "profiles/immutable-backup/compose.yml",
        "profiles/immutable-backup/publication.compose.yml",
    ]
    assert dev[0] == dev_file
    assert dev[-3:] == [*backup, "profiles/immutable-backup/development.compose.yml"]
    for release in (prod, ephemeral):
        assert release[0] == prod_file
        assert release[-3:] == [*backup, "profiles/immutable-backup/monitor.compose.yml"]
    assert prod == ephemeral
    assert ephemeral[-4] == standalone_file


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_environment_namespaces_do_not_inherit_global_compose_project(
    profile: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "tenant-prod")
    unprepared = [
        f"{env.upper()}_ENV_FILE={tmp_path / f'{env}.env'}" for env in ("dev", "prod", "ephemeral")
    ]
    for suffix in ("dev", "prod", "ephemeral"):
        _make(
            profile,
            "PROJECT_NAME=tenant",
            *unprepared,
            "check-project",
            f"ENV={suffix.upper()}",
        )
    verification = _make(profile, "--dry-run", "verify-ephemeral", "HOST_INGRESS=0")
    assert "scripts/verify.py" in verification
    assert "docker compose" not in verification
    assert "migrate" not in verification
    missing_release = "RELEASE_FILE=/nonexistent/current-release.env"
    stopped_prod = _make(profile, "--dry-run", "down-prod", missing_release)
    stopped = _make(profile, "--dry-run", "down-ephemeral", missing_release)
    removed = _make(
        profile,
        "--dry-run",
        "rm-ephemeral",
        "CONFIRM=containers volumes deployment-state",
        missing_release,
    )
    assert "scripts/rm.py" in removed
    assert '" ephemeral' in removed
    for cleanup in (stopped_prod, stopped):
        assert "/nonexistent/current-release.env" not in cleanup
        assert "scripts/down.py" in cleanup
        assert "RELEASE_BACKEND_IMAGE=" not in cleanup
        assert "down -v" not in cleanup
    assert "/nonexistent/current-release.env" not in removed
    assert "RELEASE_BACKEND_IMAGE=" not in removed
    assert "RELEASE_BACKUP_IMAGE=" not in removed


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs Docker Compose client")
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("host_ingress", ["0", "1"])
def test_release_configuration_resolves_production_project_and_volumes(
    profile: str, host_ingress: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent")
    private = tmp_path / "production.env"
    private.write_text(
        "POSTGRES_USER=app\nPOSTGRES_PASSWORD=test-only\nPOSTGRES_DB=app\n"
        f"HTTP_PORT=19080\nHTTPS_PORT=28043\nHOST_INGRESS={host_ingress}\n"
    )
    dev = tmp_path / "dev.env"
    dev.write_text("HTTP_PORT=18123\n")
    monkeypatch.delenv("HTTP_PORT", raising=False)
    monkeypatch.delenv("HTTPS_PORT", raising=False)
    manifest = tmp_path / "release.env"
    manifest.write_text(
        "RELEASE_BACKEND_IMAGE=local/backend:test\nRELEASE_WEB_IMAGE=local/web:test\n"
        "RELEASE_REVISION=test\nRELEASE_IMAGE_PREFIX=local/app\n"
    )
    for project in ("tenant-prod", "legacy-tenant"):
        config = json.loads(
            _make(
                profile,
                "-s",
                "release-bundle-config",
                "PROJECT_NAME=tenant",
                f"PROD_COMPOSE_PROJECT={project}",
                "SCAFFOLD_BACKUP_PROFILE=none",
                f"DEV_ENV_FILE={dev}",
                f"PROD_ENV_FILE={os.path.relpath(private, _repository_root())}",
                f"RELEASE_FILE={manifest}",
            )
        )
        assert config["name"] == project
        application = "app" if profile == "server-rendered-django" else "backend"
        assert config["services"][application]["image"] == "local/backend:test"
        assert config["services"]["db"]["environment"]["POSTGRES_PASSWORD"] == "test-only"
        web = "web" if profile == "server-rendered-django" else "nginx"
        assert config["services"][web]["depends_on"][application]["restart"] is True
        if profile == "server-rendered-django" and host_ingress == "0":
            assert not config["services"][web].get("ports")
            ingress = config["services"]["ingress"]
            ports = [
                (port["host_ip"], port["published"], port["target"]) for port in ingress["ports"]
            ]
            assert ports == [
                ("127.0.0.1", "19080", 80),
                ("127.0.0.1", "28043", 443),
            ]
            assert ingress["environment"]["HTTPS_PORT"] == "28043"
            assert all(mount["read_only"] for mount in ingress["volumes"])
        else:
            assert "ingress" not in config["services"]
            assert config["services"][web]["ports"][0]["published"] == "19080"
        if profile == "react-vite" and host_ingress == "0":
            nginx = config["services"]["nginx"]
            assert nginx["ports"][1]["published"] == "28043"
            assert nginx["environment"]["HTTPS_PORT"] == "28043"
            assert (
                nginx["environment"]["NGINX_ENVSUBST_FILTER"].replace("$$", "$") == "^HTTPS_PORT$"
            )
        assert all(
            volume["name"].startswith(f"{project}_") for volume in config["volumes"].values()
        )
        if profile == "server-rendered-django":
            for mount in config["services"]["web"]["volumes"]:
                assert mount["read_only"] is True
                assert mount["volume"]["nocopy"] is True
            assert not any(
                mount.get("volume", {}).get("nocopy", False)
                for mount in config["services"]["app"]["volumes"]
            )
    example = tmp_path / "ephemeral.example"
    example.write_text(
        (_repository_root() / "deploy/.env.ephemeral.example")
        .read_text()
        .replace("HTTP_PORT=18082", "HTTP_PORT=28081")
        .replace("HTTPS_PORT=18445", "HTTPS_PORT=28044")
    )
    ephemeral_private = tmp_path / "ephemeral.env"
    _make(
        profile,
        "prepare-ephemeral",
        f"EXTRA_ARGS=--profile {profile} --backup-profile none --host-ingress {host_ingress}",
        f"HOST_INGRESS={host_ingress}",
        "EPHEMERAL_COMPOSE_PROJECT=tenant-ephemeral",
        f"PREPARE_EXAMPLE={example}",
        f"EPHEMERAL_ENV_FILE={ephemeral_private}",
    )
    ephemeral = json.loads(
        read_compose_model(
            _repository_root(),
            tmp_path / "checkout",
            "config-ephemeral",
            f"SCAFFOLD_PROFILE={profile}",
            "SCAFFOLD_BACKUP_PROFILE=none",
            "EPHEMERAL_COMPOSE_PROJECT=tenant-ephemeral",
            f"EPHEMERAL_ENV_FILE={ephemeral_private}",
            f"RELEASE_FILE={manifest}",
        )
    )
    assert ephemeral["name"] == "tenant-ephemeral"
    assert ephemeral["services"]["db"]["environment"]["POSTGRES_PASSWORD"] == "release-ci-only"
    assert ephemeral["services"][web]["depends_on"][application]["restart"] is True
    if host_ingress == "1":
        assert "ingress" not in ephemeral["services"]
        origin = ephemeral["services"]["web" if profile == "server-rendered-django" else "nginx"]
        assert [(port["host_ip"], port["published"]) for port in origin["ports"]] == [
            ("127.0.0.1", "28081"),
        ]
        return
    if profile == "server-rendered-django":
        assert not ephemeral["services"]["web"].get("ports")
        ingress = ephemeral["services"]["ingress"]
        assert ingress["environment"]["HTTPS_PORT"] == "28044"
    else:
        ingress = ephemeral["services"]["nginx"]
        assert ingress["environment"]["HTTPS_PORT"] == "28044"
    assert [(port["host_ip"], port["published"]) for port in ingress["ports"]] == [
        ("127.0.0.1", "28081"),
        ("127.0.0.1", "28044"),
    ]
    assert any(
        mount["source"] == str(tmp_path / "certs") and mount["read_only"]
        for mount in ingress["volumes"]
    )


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_shared_lifecycle_commands_select_each_requested_environment(
    profile: str, tmp_path: Path
) -> None:
    default_dev = _make(profile, "--dry-run", "verify-dev")
    assert "scripts/verify.py" in default_dev
    assert "deploy/.env.common" in default_dev
    assert '"deploy/.env.dev"' in default_dev
    prepared = []
    for env in ("dev", "prod", "ephemeral"):
        private = tmp_path / f"{env}.env"
        private.write_text(
            f"COMPOSE_PROJECT_NAME=tenant-{env}\nAPPLICATION_SOURCE={'checkout' if env == 'dev' else 'release'}\n"
        )
        prepared.append(f"{env.upper()}_ENV_FILE={private}")
    for command in ("down", "ps", "logs"):
        output = _make(
            profile,
            "--dry-run",
            *prepared,
            *(f"{command}-{env}" for env in ("dev", "prod", "ephemeral")),
        )
        assert output.count(f"scripts/{command}.py") == 3
        for env in ("dev", "prod", "ephemeral"):
            assert f'--env-file "{tmp_path / f"{env}.env"}"' in output
    waiting = _make(profile, "--dry-run", "wait-prod")
    assert "scripts/wait_for_health.py" in waiting
    assert '"deploy/.env.prod"' in waiting
    prod = _make(profile, "--dry-run", "verify-prod")
    assert '"deploy/.env.prod"' in prod
    assert "scripts/verify.py" in prod
    assert "docker compose" not in prod


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_restart_aborts_before_startup_when_teardown_fails(
    profile: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recursive_make = tmp_path / "make"
    recursive_make.write_text(
        "#!/bin/sh\n"
        'case "$1" in .check-up-dev) exit 0 ;; esac\n'
        f'exec {shlex.quote(shutil.which("make") or "make")} "$@"\n'
    )
    recursive_make.chmod(0o755)
    private = tmp_path / "dev.env"
    private.write_text("COMPOSE_PROJECT_NAME=restart-test-dev\n")
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\nexit 1\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            f"SCAFFOLD_PROFILE={profile}",
            f"MAKE={recursive_make}",
            f"DEV_ENV_FILE={private}",
            "restart-dev",
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "compose --project-name restart-test-dev down --remove-orphans" in result.stdout
    assert "make up-dev" not in result.stdout


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize(
    ("target", "host_ingress", "failure"),
    [
        ("verify-dev", False, ""),
        ("verify-dev", False, "static"),
        ("verify-prod", True, ""),
        ("verify-prod", True, "static"),
        ("verify-prod", True, "scheme"),
        ("verify-prod", True, "slash"),
        ("verify-prod", False, ""),
        ("verify-prod", False, "redirect"),
        ("verify-prod", False, "cookie"),
    ],
)
def test_verification_checks_static_delivery_and_live_ingress(
    profile: str,
    target: str,
    host_ingress: bool,
    failure: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    curl = tmp_path / "curl"
    log = tmp_path / "requests"
    common = tmp_path / "common.env"
    common.write_text(f"SCAFFOLD_PROFILE={profile}\nAPP_HOST=127.0.0.1\n")
    dev = tmp_path / "dev.env"
    dev.write_text("VERIFY_ROUTE=local-http\nHTTP_PORT=18123\n")
    prod = tmp_path / "prod.env"
    prod.write_text(
        f"VERIFY_ROUTE=https\nHTTP_PORT=19000\nHOST_INGRESS_HOST=smoke.test\nHOST_INGRESS={int(host_ingress)}\n"
        "HTTPS_PORT=19443\nHTTPS_CA=~/local-ca.crt\n"
    )
    url_root = "https://smoke.test" if host_ingress else "https://127.0.0.1:19443"
    if target == "verify-dev":
        url_root = "http://127.0.0.1:18123"
    curl.write_text(
        "#!/bin/sh\n"
        "for url; do :; done\n"
        'printf "%s\\n" "$url" >> "$REQUEST_LOG"\n'
        'echo "$*" >> "$REQUEST_LOG.args"\n'
        'case "$url" in\n'
        '  */static/smoketest.txt) [ "$FAILURE" != static ] || exit 22 ;;\n'
        "  http://127.0.0.1:19000/api/healthz)\n"
        '    case "$*" in *X-Forwarded-Proto*) exit 1 ;; esac\n'
        '    if [ "$FAILURE" = scheme ]; then printf 200; else printf 301; fi; exit 0 ;;\n'
        "  http://127.0.0.1:19000/admin)\n"
        '    case "$*" in *"Host: smoke.test"*"X-Forwarded-Proto: https"*) ;; *) exit 1 ;; esac\n'
        '    if [ "$FAILURE" != slash ]; then echo "Location: /admin/"; fi ;;\n'
        "  http://127.0.0.1:19000/)\n"
        '    if [ "$FAILURE" != redirect ]; then echo "Location: https://smoke.test:19443/"; fi ;;\n'
        '  */admin/) echo "Location: /admin/login/?next=/admin/" ;;\n'
        "  */admin/login/)\n"
        '    case "$*" in *" -L "*) exit 1 ;; esac\n'
        '    if [ "$FAILURE" != cookie ]; then echo "Set-Cookie: csrftoken=abc; Secure"; fi ;;\n'
        "esac\n"
        'printf "%s\\n" "$HOME_BODY"\n'
    )
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("REQUEST_LOG", str(log))
    monkeypatch.setenv("FAILURE", failure)
    monkeypatch.setenv(
        "HOME_BODY",
        "<main>Django</main>" if profile == "server-rendered-django" else '<div id="root"></div>',
    )
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            f"COMMON_ENV_FILE={common}",
            f"DEV_ENV_FILE={dev}",
            f"PROD_ENV_FILE={prod}",
            target,
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    requests = log.read_text().splitlines()
    assert requests[:3] == [
        f"{url_root}/api/healthz",
        f"{url_root}/api/healthz",
        f"{url_root}/static/smoketest.txt",
    ]
    assert (result.returncode != 0) == bool(failure), result.stderr
    assert (f"{url_root}/" in requests) == (failure != "static")
    if target == "verify-prod" and not failure:
        arguments = (tmp_path / "requests.args").read_text().splitlines()
        assert f"--cacert {Path.home() / 'local-ca.crt'}" in arguments[0]
        assert ("--resolve smoke.test:443:127.0.0.1" in arguments[0]) == host_ingress
        assert all(
            "--resolve" not in args and "--cacert" not in args
            for args in arguments
            if "http://" in args
        )
        origin = "http://127.0.0.1:19000"
        assert requests[4:] == (
            [f"{origin}/admin", f"{origin}/admin/", f"{origin}/api/healthz"]
            if host_ingress
            else [f"{origin}/", f"{url_root}/admin/", f"{url_root}/admin/login/"]
        )


def test_wait_only_probes_the_selected_health_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prod = tmp_path / "prod.env"
    prod.write_text("VERIFY_ROUTE=https\nHOST_INGRESS=1\nHOST_INGRESS_HOST=ready.example\n")
    dev = tmp_path / "dev.env"
    dev.write_text("VERIFY_ROUTE=local-http\nHTTP_PORT=18123\n")
    log = tmp_path / "requests"
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\nfor url; do :; done\nprintf "%s\\n" "$url" >> "$REQUEST_LOG"\n')
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("REQUEST_LOG", str(log))

    output = _make("react-vite", f"DEV_ENV_FILE={dev}", f"PROD_ENV_FILE={prod}", "wait-prod")
    assert "Backend is up" in output
    assert log.read_text().splitlines() == ["https://ready.example/api/healthz"]


def test_verify_dev_requires_a_configured_port(tmp_path: Path) -> None:
    common = tmp_path / "common.env"
    common.write_text("SCAFFOLD_PROFILE=react-vite\nAPP_HOST=127.0.0.1\n")
    private = tmp_path / "dev.env"
    private.write_text("VERIFY_ROUTE=local-http\n")
    result = subprocess.run(
        [
            "make",
            "verify-dev",
            f"COMMON_ENV_FILE={common}",
            f"DEV_ENV_FILE={private}",
            "PROD_ENV_FILE=/dev/null",
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert f"Missing HTTP_PORT. Checked {common} and {private}." in result.stderr


def _record_release_profile(checkout: Path, profile: str) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "--allow-empty",
            "-qm",
            "fixture",
        ],
        cwd=checkout,
        check=True,
    )
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=checkout, text=True
    ).strip()
    releases = checkout / "deploy/releases"
    releases.mkdir(parents=True)
    manifest = releases / f"{revision}.env"
    manifest.write_text(f"SCAFFOLD_PROFILE={profile}\n")
    return manifest


def test_verify_ephemeral_uses_private_ingress_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = tmp_path / "ephemeral.env"
    _record_release_profile(tmp_path, "server-rendered-django")
    private.write_text(
        "VERIFY_ROUTE=origin\nHOST_INGRESS=0\nHTTP_PORT=18082\nHTTPS_PORT=29445\nHTTPS_CA=/example/certs/server.crt\n"
        "COMPOSE_PROJECT_NAME=test-ephemeral\n"
    )
    prod = tmp_path / "prod.env"
    prod.write_text("HOST_INGRESS=1\nHTTPS_PORT=19445\n")
    curl = tmp_path / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        "for url; do :; done\n"
        'printf "%s\\n" "$url" >> "$REQUEST_LOG"\n'
        "printf '<div id=\"root\"></div>\\n'\n"
    )
    curl.chmod(0o755)
    log = tmp_path / "requests"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("REQUEST_LOG", str(log))
    result = subprocess.run(
        [
            "make",
            "-f",
            str(_repository_root() / "Makefile"),
            "verify-ephemeral",
            f"EPHEMERAL_ENV_FILE={private}",
            f"PROD_ENV_FILE={prod}",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Homepage does not match the application profile" in result.stderr
    assert log.read_text().splitlines()[0] == "https://127.0.0.1:29445/api/healthz"


@pytest.mark.parametrize(
    ("profile", "service"),
    [("react-vite", "backend"), ("server-rendered-django", "app")],
)
def test_integration_restarts_application_after_failed_file_probe(
    profile: str, service: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _record_release_profile(tmp_path, profile)
    private = tmp_path / "ephemeral.env"
    private.write_text(
        "VERIFY_ROUTE=origin\nHOST_INGRESS=1\nHTTP_PORT=18082\n"
        "COMPOSE_PROJECT_NAME=integration-ephemeral\n"
    )
    log = tmp_path / "operations"
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$OPERATION_LOG"\n')
    docker.chmod(0o755)
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\nfor url; do :; done\nprintf "%s\\n" "$url" >> "$OPERATION_LOG"\n')
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("OPERATION_LOG", str(log))

    result = subprocess.run(
        [
            "make",
            "-f",
            str(_repository_root() / "Makefile"),
            "integration-test-ephemeral",
            f"EPHEMERAL_ENV_FILE={private}",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Static smoke test did not return STATIC_OK" in result.stderr
    operations = log.read_text().splitlines()
    assert operations[:2] == [
        "http://127.0.0.1:18082/api/healthz",
        f"compose --project-name integration-ephemeral exec -T {service} python -m app.manage test_deployment",
    ]
    assert operations[-3:] == [
        f"compose --project-name integration-ephemeral stop {service}",
        "http://127.0.0.1:18082/static/smoketest.txt",
        f"compose --project-name integration-ephemeral start {service}",
    ]
    assert not manifest.with_suffix(".integration-check.json").exists()


@pytest.mark.parametrize("environment", ["dev", "prod"])
@pytest.mark.parametrize(
    ("profile", "service"), [("react-vite", "backend"), ("server-rendered-django", "app")]
)
@pytest.mark.parametrize("writes_succeed", [True, False])
def test_integration_uses_prepared_application_and_keeps_services_running(
    environment: str,
    profile: str,
    service: str,
    writes_succeed: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    common = tmp_path / "common.env"
    common.write_text(
        f"SCAFFOLD_PROFILE={'server-rendered-django' if profile == 'react-vite' else 'react-vite'}\n"
        "SCAFFOLD_BACKUP_PROFILE=none\n"
    )
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"SCAFFOLD_PROFILE={profile}\nCOMPOSE_PROJECT_NAME=integration-{environment}\n"
        f"VERIFY_ROUTE={'local-http' if environment == 'dev' else 'https'}\n"
        "APP_HOST=127.0.0.1\nHTTP_PORT=18080\nHOST_INGRESS=1\nHOST_INGRESS_HOST=prod.example\n"
    )
    log = tmp_path / "operations"
    docker = tmp_path / "docker"
    docker.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> "$OPERATION_LOG"\nexit {0 if writes_succeed else 1}\n'
    )
    docker.chmod(0o755)
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\nfor url; do :; done\nprintf "%s\\n" "$url" >> "$OPERATION_LOG"\n')
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("OPERATION_LOG", str(log))
    result = subprocess.run(
        [
            "make",
            "-f",
            str(_repository_root() / "Makefile"),
            f"integration-test-{environment}",
            f"COMMON_ENV_FILE={common}",
            f"{environment.upper()}_ENV_FILE={private}",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    if environment == "prod":
        assert result.returncode != 0
        assert "No rule to make target" in result.stderr
        rejected = subprocess.run(
            [
                "python3",
                str(_repository_root() / "scripts/integration_test.py"),
                str(common),
                str(private),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )
        assert rejected.returncode != 0
        assert "only in development and ephemeral" in rejected.stderr
        assert not log.exists()
        return
    assert (result.returncode == 0) == writes_succeed, result.stderr
    base = "http://127.0.0.1:18080" if environment == "dev" else "https://prod.example"
    assert log.read_text().splitlines() == [
        f"{base}/api/healthz",
        f"compose --project-name integration-{environment} exec -T {service} python -m app.manage test_deployment",
    ]


def test_server_rendered_release_path_builds_and_tests_its_exact_images(tmp_path: Path) -> None:
    fixture = tmp_path / "ephemeral.env"
    fixture.write_text("HOST_INGRESS=0\nSCAFFOLD_PROFILE=server-rendered-django\n")
    env_file = f"EPHEMERAL_ENV_FILE={fixture}"
    build = _make("server-rendered-django", "--dry-run", "build")
    verify = _make("server-rendered-django", "--dry-run", "up-ephemeral", env_file)
    smoke = _make("server-rendered-django", "--dry-run", "verify-ephemeral", "HOST_INGRESS=0")
    integration = _make(
        "server-rendered-django", "--dry-run", "integration-test-ephemeral", env_file
    )
    logs = _make("server-rendered-django", "--dry-run", "logs-ephemeral", env_file)

    assert "profiles/server-rendered-django/backend.Dockerfile" in build
    assert "profiles/server-rendered-django/release-nginx.Dockerfile" in build
    assert "deploy/nginx/Dockerfile" not in build
    assert "--backend-user app" in build
    assert "--web-user nginx" in build
    assert "scripts/up.py" in verify
    assert "--manifest" in verify
    assert "scripts/verify.py" in smoke
    assert "scripts/integration_test.py" in integration
    assert str(fixture) in integration
    assert "--compose" not in integration
    assert "scripts/logs.py" in logs


def test_server_rendered_release_preserves_manifest_deploy_and_rollback_contract() -> None:
    makefile = (_repository_root() / "profiles/server-rendered-django/profile.mk").read_text()
    makefile += (_repository_root() / "Makefile").read_text()

    for target in (
        "build",
        "verify-ephemeral",
        "publish",
        "rollback-prod",
        "down-ephemeral",
        "logs-ephemeral",
    ):
        assert f"\n{target}:" in makefile
    assert "RELEASE_BACKEND_IMAGE=%s" in makefile
    assert "RELEASE_WEB_IMAGE=%s" in makefile
    assert "docker image inspect" in makefile
    assert "up-%:" in makefile


@pytest.mark.parametrize(
    ("target", "extra_arguments", "failure"),
    (
        (
            "up-ephemeral",
            ("EPHEMERAL_ENV_FILE={ci_env_file}", "RELEASE_FILE={release_file}"),
            "migration",
        ),
        (
            "up-ephemeral",
            ("EPHEMERAL_ENV_FILE={ci_env_file}", "RELEASE_FILE={release_file}"),
            "revision",
        ),
        ("up-dev", ("DEV_ENV_FILE={ci_env_file}",), "migration"),
        ("up-dev", ("DEV_ENV_FILE={ci_env_file}",), "image"),
        ("up-dev", ("DEV_ENV_FILE={ci_env_file}",), ""),
    ),
)
def test_startup_requires_prepared_images_and_successful_migration(
    tmp_path: Path,
    target: str,
    extra_arguments: tuple[str, ...],
    failure: str,
) -> None:
    docker_log = tmp_path / "docker.log"
    fake_docker = tmp_path / "docker"
    real_docker = shutil.which("docker")
    config_check = (
        f'  *" config --quiet") {shlex.quote(real_docker)} "$@" ;;\n' if real_docker else ""
    )
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=_repository_root(), text=True
    ).strip()
    image = "sha256:" + "a" * 64
    fake_docker.write_text(
        "#!/bin/sh\n"
        'printf "%s %s\\n" "${COMPOSE_PROJECT_NAME:-build}" "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        + config_check
        + '  *" config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        f'  *"config --images") echo {image} ;;\n'
        f"  image*) echo linux/arm64 {image}; [ '{failure}' != image ] ;;\n"
        f'  *"app.manage migrate"*) [ "{failure}" != migration ] ;;\n'
        "esac\n"
    )
    fake_docker.chmod(0o755)
    release_file = tmp_path / "release.env"
    release_file.write_text(
        f"SCAFFOLD_PROFILE=server-rendered-django\nRELEASE_BACKEND_IMAGE={image}\n"
        f"RELEASE_WEB_IMAGE={image}\nRELEASE_REVISION={'0' * 40 if failure == 'revision' else revision}\n"
        "RELEASE_IMAGE_PREFIX=local/app\n"
    )
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    suffix = target.removeprefix("up-")
    source = "checkout" if suffix == "dev" else "release"
    ci_env_file = tmp_path / "release-ci.env"
    ci_env_file.write_text(
        "POSTGRES_HOST=db\n"
        "HOST_INGRESS=1\nSCAFFOLD_PROFILE=server-rendered-django\nSCAFFOLD_BACKUP_PROFILE=none\n"
        f"COMPOSE_PROJECT_NAME={_repository_root().name}-{suffix}\nAPPLICATION_SOURCE={source}\n"
        f"DEPLOYMENT_STATE_PATH={state}\nREQUIRE_RELEASE_VALIDATION=0\n"
    )
    arguments = tuple(
        argument.format(release_file=release_file, ci_env_file=ci_env_file)
        for argument in extra_arguments
    )
    environment = os.environ.copy()
    environment["DOCKER_LOG"] = str(docker_log)
    environment["PATH"] = f"{tmp_path}:{environment['PATH']}"
    environment["DOCKER_HOST"] = "unix:///nonexistent"
    environment["DOCKER_DEFAULT_PLATFORM"] = "linux/arm64"
    environment["COMPOSE_JSON"] = json.dumps(
        {
            "services": {
                "app": {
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
                "web": {"image": image, "ports": [{"host_ip": "127.0.0.1", "published": "18080"}]},
                "db": {
                    "image": "postgres@" + image,
                    "environment": {
                        "POSTGRES_USER": "app",
                        "POSTGRES_PASSWORD": "app",
                        "POSTGRES_DB": "app",
                    },
                },
            }
        }
    )

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "SCAFFOLD_PROFILE=server-rendered-django",
            "SCAFFOLD_BACKUP_PROFILE=none",
            target,
            *arguments,
        ],
        cwd=_repository_root(),
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert (result.returncode != 0) == bool(failure), result.stderr
    commands = docker_log.read_text().splitlines()
    if failure == "revision":
        assert "recorded release revision does not match HEAD" in result.stderr
        assert all(" config --format json" in command for command in commands)
        return
    if failure == "image":
        assert "Run make setup" in result.stderr
        assert not any(" up " in command or " run " in command for command in commands)
        return
    assert all(
        command.startswith(f"{_repository_root().name}-{suffix} ")
        for command in commands
        if " compose " in command
    )
    database_start = next(
        index
        for index, command in enumerate(commands)
        if "up -d --wait --no-build --pull never db" in command
    )
    failed_migration = next(
        index
        for index, command in enumerate(commands)
        if "run --rm --no-deps --pull never app python -m app.manage migrate" in command
    )
    assert database_start < failed_migration
    assert any(command.endswith("up -d --no-build --pull never") for command in commands) == (
        not failure
    )
    assert not any("exec -T app" in command for command in commands)


def test_server_rendered_only_selector_runs_the_shared_release_publication() -> None:
    workflow = (_repository_root() / ".github/workflows/ci.yml").read_text()
    server_job = workflow.split("  server-rendered-profile:", 1)[1].split("\n  backend:", 1)[0]
    gate_job = workflow.split("  immutable-release-gate:", 1)[1].split("\n  immutable-release:", 1)[
        0
    ]
    release_job = workflow.split("  immutable-release:", 1)[1]

    assert "make ci-ephemeral" in server_job
    assert "needs: [profile-selection, server-rendered-profile, backend]" in gate_job
    assert "scripts/check-immutable-release-gate" in gate_job
    assert "--react-result '${{ needs.backend.result }}'" in gate_job
    assert "--server-rendered-result '${{ needs.server-rendered-profile.result }}'" in gate_job
    assert "needs: [profile-selection, immutable-release-gate]" in release_job
    assert "always()" in release_job
    assert "needs.immutable-release-gate.result == 'success'" in release_job
    assert "make build" not in release_job
    assert "make up-ephemeral" not in release_job
    assert "make verify-ephemeral" not in release_job
    assert "make integration-test-ephemeral" not in release_job
    assert "docker image load" in release_job
    assert release_job.count("docker image inspect --format '{{.Id}}'") == 3
    assert 'docker image tag "$backup" "$RELEASE_BACKUP_TAG"' in release_job
    assert "docker image save" in server_job
    assert "for check in image-check integration-check runtime-check; do" in server_job
    assert (
        "for check in source-check image-check integration-check runtime-check; do" in release_job
    )
    archive = "name: tested-release-images${{ matrix.suffix }}"
    assert archive in server_job and archive in release_job
    assert "strategy: &release-platforms" in server_job
    assert 'runner: ubuntu-latest\n            suffix: ""' in server_job
    assert 'runner: ubuntu-24.04-arm\n            suffix: "-arm64"' in server_job
    assert workflow.count("strategy: *release-platforms") == 2
    assert workflow.count("runs-on: ${{ matrix.runner }}") == 3
    assert "name: release-${{ github.sha }}${{ matrix.suffix }}" in release_job
    assert 'tag="${GITHUB_SHA}${RELEASE_TAG_SUFFIX}"' in release_job
    assert '"containerd-snapshotter":true' in server_job
    assert workflow.count("- *release-image-store") == 2
    assert 'if [[ "${published##*@}" != "$image" ]]; then' in release_job
    assert release_job.count("uses: anchore/sbom-action@v0") == 3
    assert "RELEASE_BACKEND_SBOM" in release_job
    assert "RELEASE_WEB_SBOM" in release_job
    assert "RELEASE_BACKUP_SBOM" in release_job
    assert "make publish" in release_job
    assert "RELEASE_BACKEND_IMAGE=//p" in release_job
    assert "RELEASE_WEB_IMAGE=//p" in release_job
    assert "RELEASE_BACKUP_IMAGE=//p" in release_job
