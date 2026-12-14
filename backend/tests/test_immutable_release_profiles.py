from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest


def _repository_root() -> Path:
    configured_root = os.getenv("REPO_DIR")
    if configured_root is not None:
        return Path(configured_root)
    return Path(__file__).resolve().parents[2]


def _make(profile: str, *arguments: str) -> str:
    result = subprocess.run(
        ["make", "--no-print-directory", f"SCAFFOLD_PROFILE={profile}", *arguments],
        cwd=_repository_root(),
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def test_react_release_path_remains_selected_by_the_react_profile() -> None:
    build = _make("react-vite", "--dry-run", "build")
    verify = _make("react-vite", "--dry-run", "up-ephemeral", "verify-ephemeral", "HOST_INGRESS=0")
    integration = _make("react-vite", "--dry-run", "integration-test-ephemeral", "HOST_INGRESS=0")
    logs = _make("react-vite", "--dry-run", "logs-ephemeral", "HOST_INGRESS=0")
    initialize = _make(
        "react-vite",
        "--dry-run",
        "initialize-release",
        "SELECTED_ENV=PROD",
        "COMPOSE_MODE=release",
        "COMPOSE=$(COMPOSE_COMMAND)",
    )

    assert 'backend/Dockerfile" --target prod' in build
    assert 'docker build -f "$context/deploy/nginx/Dockerfile"' in build
    assert "profiles/server-rendered-django" not in build
    assert "deploy/docker-compose.release.yml" in verify
    assert "--env-file deploy/releases/" in verify
    assert "HOST_INGRESS_PORT=18082" in verify
    assert "https://127.0.0.1:18445/api/healthz" in verify
    assert '"runtime-check"' in verify
    write_probe = integration.index("exec -T backend python -m app.manage test_deployment")
    ready_probe = integration.index("Waiting for backend on https://127.0.0.1:18445/api/healthz")
    assert ready_probe < write_probe
    assert integration.index('"integration-check"') > integration.index("stop backend")
    assert write_probe < integration.index("stop backend")
    assert "stop backend" in integration
    assert "start backend" in integration
    assert "/static/smoketest.txt" in integration
    assert "/media/" not in integration
    assert "docker-compose.ephemeral.yml" in logs
    assert "logs -f --tail=200" in logs
    assert "pull backend nginx" in initialize
    assert "run --rm --no-deps backend python -m app.manage migrate" in initialize
    assert "collectstatic --noinput --clear" in initialize


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("environment", ["prod", "ephemeral"])
def test_recorded_release_teardown_needs_no_manifest(profile: str, environment: str) -> None:
    missing_release = "RELEASE_FILE=/nonexistent/current-release.env"
    output = _make(profile, "--dry-run", f"down-{environment}", missing_release)
    assert "/nonexistent/current-release.env" not in output
    assert "RELEASE_BACKEND_IMAGE=" in output
    assert "RELEASE_BACKUP_IMAGE=" in output


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs Docker Compose client")
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("host_ingress", ["0", "1"])
def test_release_configuration_resolves_production_project_and_volumes(
    profile: str, host_ingress: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent")
    private = tmp_path / "production.env"
    private.write_text(
        "POSTGRES_USER=app\nPOSTGRES_PASSWORD=test-only\nPOSTGRES_DB=app\nHOST_INGRESS_PORT=19080\n"
    )
    monkeypatch.delenv("HOST_INGRESS_PORT", raising=False)
    monkeypatch.delenv("RELEASE_HTTP_PORT", raising=False)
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
                f"COMPOSE_PROJECT_PROD={project}",
                "SCAFFOLD_BACKUP_PROFILE=none",
                f"HOST_INGRESS={host_ingress}",
                "HTTPS_PORT_PROD=28043",
                f"ENV_FILE_PROD={os.path.relpath(private, _repository_root())}",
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
            assert ingress["environment"]["INGRESS_HTTPS_PORT"] == "28043"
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
    ephemeral = json.loads(
        _make(
            profile,
            "-s",
            "release-bundle-config",
            "SELECTED_ENV=EPHEMERAL",
            "COMPOSE_MODE=release",
            "COMPOSE=$(COMPOSE_COMMAND)",
            "SCAFFOLD_BACKUP_PROFILE=none",
            "COMPOSE_PROJECT_EPHEMERAL=tenant-ephemeral",
            f"ENV_FILE_EPHEMERAL={os.path.relpath(private, _repository_root())}",
            f"RELEASE_FILE={manifest}",
            "HTTP_PORT_EPHEMERAL=28081",
            "HTTPS_PORT_EPHEMERAL=28044",
            "HTTPS_PORT_PROD=28043",
            f"HOST_INGRESS={host_ingress}",
        )
    )
    assert ephemeral["name"] == "tenant-ephemeral"
    assert ephemeral["services"]["db"]["environment"]["POSTGRES_PASSWORD"] == "test-only"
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
        assert ingress["environment"]["INGRESS_HTTPS_PORT"] == "28044"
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
@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
def test_lifecycle_commands_use_the_requested_project(
    profile: str, environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "unrelated")
    for commands in (("up",), ("down", "logs", "ps")):
        output = _make(
            profile,
            "--dry-run",
            "PROJECT_NAME=tenant",
            *(f"{command}-{environment}" for command in commands),
        )
        projects = re.findall(r"COMPOSE_PROJECT_NAME=([^\s]+)", output)
        assert set(projects) == {f"tenant-{environment}"}
    assert "down --remove-orphans" in output
    assert "down -v" not in output
    assert "--volumes" not in output


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_verify_dev_uses_configured_http_endpoint(profile: str) -> None:
    default_dev = _make(profile, "--dry-run", "verify-dev")
    assert "http://127.0.0.1:8080/api/healthz" in default_dev
    assert "http://localhost" not in default_dev
    if profile == "server-rendered-django":
        assert "Host: 127.0.0.1" in default_dev
        assert "Host: localhost" not in default_dev
    custom_port = _make(
        profile, "--dry-run", "verify-dev", "HTTP_PORT_DEV=18123", "APP_HOST=dev.example"
    )
    assert "http://127.0.0.1:18123/api/healthz" in custom_port
    assert "Host: dev.example" in custom_port


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_verify_prod_uses_configured_https_endpoint(profile: str) -> None:
    waiting = _make(
        profile,
        "--dry-run",
        "PROJECT_NAME=tenant",
        "wait-prod",
        "URL_ROOT_DEV=http://dev.example",
        "URL_ROOT_PROD=https://tenant.example:9443",
    )
    assert "COMPOSE_PROJECT_NAME=tenant-prod" in waiting
    assert "tenant-dev" not in waiting
    assert "X-Forwarded-Proto" not in waiting
    assert "https://tenant.example:9443/api/healthz" in waiting
    assert "http://dev.example" not in waiting
    smoke = _make(
        profile,
        "--dry-run",
        "verify-prod",
        "HOST_INGRESS=1",
        "HOST_INGRESS_PORT=19080",
        "RELEASE_HTTP_PORT=28080",
        "APP_HOST=dev.example",
        "HOST_INGRESS_HOST=tenant.example",
    )
    assert "https://tenant.example/api/healthz" in smoke
    assert "Waiting for backend on https://tenant.example/api/healthz" in smoke
    assert "--proto '=https' --proto-redir '=https' -L" in smoke
    assert smoke.count("/static/smoketest.txt") == 1
    assert smoke.count("grep -qi") == 1
    direct = _make(
        profile,
        "--dry-run",
        "verify-prod",
        "HOST_INGRESS=0",
        "HOST_INGRESS_PORT=19080",
        "HOST_INGRESS_HOST=tenant.example",
        "CURL_FLAGS=-k",
    )
    assert "https://127.0.0.1:18443/api/healthz" in direct
    assert "--cacert 'deploy/nginx/certs/server.crt'" in direct
    assert "X-Forwarded-Proto" not in direct
    assert "curl -k" not in direct
    assert "X-Forwarded-Proto" not in smoke.split("validate_ingress.py", 1)[0]
    assert "validate_ingress.py" in smoke


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("environment", ["prod", "ephemeral"])
def test_verify_recorded_release_checks_both_ingress_modes(profile: str, environment: str) -> None:
    standalone = _make(
        profile,
        "--dry-run",
        f"verify-{environment}",
        "HOST_INGRESS=0",
        "HTTP_PORT_EPHEMERAL=28081",
        "HOST_INGRESS_PORT=28081",
    )
    assert "http://127.0.0.1:28081/" in standalone
    assert "location: https://127.0.0.1:" in standalone
    assert "/admin/login/\\?next=/admin/" in standalone
    assert "set-cookie: csrftoken=.*; secure" in standalone
    origin = _make(
        profile,
        "--dry-run",
        f"verify-{environment}",
        "HOST_INGRESS=1",
        "HTTP_PORT_EPHEMERAL=28081",
        "HOST_INGRESS_PORT=28081",
    )
    assert "http://127.0.0.1:28081/api/healthz" in origin
    assert "Django admin slash redirect was not routed" in origin
    assert "X-Forwarded-Proto: https" in origin
    assert "config --format json" in origin
    assert "validate_ingress" in origin
    assert "docker compose" in standalone and " logs || true" in standalone
    assert "migrate" not in origin
    assert "up -d" not in origin
    assert ("record_runtime_check.py" in origin) == (environment == "ephemeral")


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_restart_aborts_before_startup_when_teardown_fails(profile: str, environment: str) -> None:
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            f"SCAFFOLD_PROFILE={profile}",
            "COMPOSE=false",
            "CHECK_RELEASE_TLS=true",
            "RECORDED_HISTORY=true",
            f"restart-{environment}",
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "false down --remove-orphans" in result.stdout
    assert f"up-{environment}" not in result.stdout


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("environment", ["dev", "prod"])
@pytest.mark.parametrize("missing_static", [False, True])
def test_smoke_requires_static_delivery_in_both_profiles(
    profile: str,
    environment: str,
    missing_static: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = f"verify-{environment}"
    curl = tmp_path / "curl"
    log = tmp_path / "requests"
    scheme = "http" if environment == "dev" else "https"
    url_root = f"{scheme}://smoke.test"
    url_variable = "URL_ROOT_DEV" if environment == "dev" else "URL_ROOT_PROD"
    curl.write_text(
        "#!/bin/sh\n"
        "for url; do :; done\n"
        'printf "%s\\n" "$url" >> "$REQUEST_LOG"\n'
        'case "$url" in\n'
        '  */static/smoketest.txt) if [ "$MISSING_STATIC" = 1 ]; then exit 22; fi ;;\n'
        '  http://127.0.0.1:*/ ) printf "location: https://127.0.0.1:18443/\\n" ;;\n'
        '  */admin/) printf "location: /admin/login/?next=/admin/\\n" ;;\n'
        '  */admin/login/) printf "set-cookie: csrftoken=test; secure\\n" ;;\n'
        "esac\n"
        'printf "%s\\n" "$HOME_BODY"\n'
    )
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("REQUEST_LOG", str(log))
    monkeypatch.setenv("MISSING_STATIC", str(int(missing_static)))
    monkeypatch.setenv(
        "HOME_BODY",
        "<main>Django</main>" if profile == "server-rendered-django" else '<div id="root"></div>',
    )
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            f"SCAFFOLD_PROFILE={profile}",
            "HOST_INGRESS=0",
            f"{url_variable}={url_root}",
            "HOST_INGRESS_HOST=127.0.0.1",
            "HTTPS_PORT_PROD=18443",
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
    assert (result.returncode != 0) == missing_static
    assert (f"{url_root}/" in requests) != missing_static


def test_server_rendered_release_path_builds_and_tests_its_exact_images() -> None:
    build = _make("server-rendered-django", "--dry-run", "build")
    verify = _make("server-rendered-django", "--dry-run", "up-ephemeral", "HOST_INGRESS=0")
    smoke = _make("server-rendered-django", "--dry-run", "verify-ephemeral", "HOST_INGRESS=0")
    integration = _make(
        "server-rendered-django", "--dry-run", "integration-test-ephemeral", "HOST_INGRESS=0"
    )
    logs = _make("server-rendered-django", "--dry-run", "logs-ephemeral")

    assert "profiles/server-rendered-django/backend.Dockerfile" in build
    assert "profiles/server-rendered-django/release-nginx.Dockerfile" in build
    assert "deploy/nginx/Dockerfile" not in build
    assert "--backend-user app" in build
    assert "--web-user nginx" in build
    assert "profiles/server-rendered-django/release.compose.yml" in verify
    assert "--deploy" in verify and "deploy-release" in verify
    deploy = _make(
        "server-rendered-django",
        "--dry-run",
        "deploy-release",
        "HOST_INGRESS=0",
        "SELECTED_ENV=EPHEMERAL",
        "COMPOSE_MODE=release",
        "COMPOSE=$(COMPOSE_COMMAND)",
    )
    db_start = deploy.index("up -d --no-build db")
    production_check = deploy.index("python -m app.manage check --deploy")
    migration = deploy.index("python -m app.manage migrate")
    static_collection = deploy.index("python -m app.manage collectstatic --noinput --clear")
    application_start = deploy.index("up -d --no-build\n")
    assert db_start < production_check < migration < static_collection < application_start
    assert deploy.count("run --rm --no-deps app") == 3
    assert "up -d --no-build db app" not in deploy
    assert "exec -T app python -m app.manage migrate" not in deploy
    assert "/static/smoketest.txt" in smoke
    assert " logs || true" in smoke
    before_stop, after_stop = integration.split("stop app", 1)
    assert before_stop.index("Waiting for backend on https://127.0.0.1:18445/api/healthz") < (
        before_stop.index("exec -T app python -m app.manage test_deployment")
    )
    assert "/media/release-smoketest.txt" in before_stop
    assert "start app" in after_stop
    for path in ("static/smoketest.txt", "media/release-smoketest.txt"):
        url = f"https://127.0.0.1:18445/{path}"
        assert url in after_stop
    assert "profiles/server-rendered-django/release.compose.yml" in logs
    assert "logs -f --tail=200" in logs


def test_server_rendered_release_preserves_manifest_deploy_and_rollback_contract() -> None:
    makefile = (_repository_root() / "profiles/server-rendered-django/profile.mk").read_text()
    makefile += (_repository_root() / "Makefile").read_text()

    for target in (
        "build",
        "initialize-ephemeral",
        "initialize-release",
        "verify-ephemeral",
        "publish",
        "deploy-release",
        "rollback-release",
        "down-ephemeral",
        "logs-ephemeral",
    ):
        assert f"\n{target}:" in makefile
    assert "RELEASE_BACKEND_IMAGE=%s" in makefile
    assert "RELEASE_WEB_IMAGE=%s" in makefile
    assert "docker image inspect" in makefile
    assert "deploy-release: initialize-release" in makefile
    assert "rollback-release: deploy-release" in makefile


@pytest.mark.parametrize(
    ("target", "extra_arguments", "stale"),
    (
        (
            "up-ephemeral",
            ("ENV_FILE_EPHEMERAL={ci_env_file}", "RELEASE_FILE={release_file}"),
            False,
        ),
        (
            "up-ephemeral",
            ("ENV_FILE_EPHEMERAL={ci_env_file}", "RELEASE_FILE={release_file}"),
            True,
        ),
        (
            "deploy-release",
            (
                "RELEASE_FILE={release_file}",
                "SELECTED_ENV=PROD",
                "COMPOSE_MODE=release",
                "COMPOSE=$(COMPOSE_COMMAND)",
            ),
            False,
        ),
    ),
)
def test_failed_migration_never_starts_a_persistent_application(
    tmp_path: Path,
    target: str,
    extra_arguments: tuple[str, ...],
    stale: bool,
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
        + '  *" config --format json") test -f "$ENV_FILE" || exit 24; printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"run --rm --no-deps app python -m app.manage migrate"*) exit 23 ;;\n'
        "esac\n"
    )
    fake_docker.chmod(0o755)
    release_file = tmp_path / "release.env"
    release_file.write_text(
        f"SCAFFOLD_PROFILE=server-rendered-django\nRELEASE_BACKEND_IMAGE={image}\n"
        f"RELEASE_WEB_IMAGE={image}\nRELEASE_REVISION={'0' * 40 if stale else revision}\n"
        "RELEASE_IMAGE_PREFIX=local/app\n"
    )
    prod_file = tmp_path / "production.env"
    prod_file.write_text("POSTGRES_USER=app\nPOSTGRES_PASSWORD=test-only\nPOSTGRES_DB=app\n")
    ci_env_file = tmp_path / "release-ci.env"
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
            "name": f"{_repository_root().name}-ephemeral",
            "services": {
                "app": {
                    "image": image,
                    "environment": {
                        "RELEASE_REVISION": revision,
                        "DJANGO_SECRET_KEY": "test-only",
                        "DJANGO_ALLOWED_HOSTS": "127.0.0.1",
                        "DATABASE_URL": "postgresql://app:release-ci-only@db:5432/app",
                    },
                },
                "web": {"image": image},
                "db": {
                    "image": "postgres@" + image,
                    "environment": {
                        "POSTGRES_USER": "app",
                        "POSTGRES_PASSWORD": "release-ci-only",
                        "POSTGRES_DB": "app",
                    },
                },
            },
        }
    )

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "SCAFFOLD_PROFILE=server-rendered-django",
            "SCAFFOLD_BACKUP_PROFILE=none",
            "HOST_INGRESS=0",
            f"ENV_FILE_PROD={prod_file}",
            f"DEPLOYMENT_STATE_DIR={tmp_path / 'state'}",
            target,
            *arguments,
        ],
        cwd=_repository_root(),
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert result.returncode != 0
    assert docker_log.is_file(), result.stderr
    commands = [
        command
        for command in docker_log.read_text().splitlines()
        if not command.endswith(" config --environment")
    ]
    if stale:
        assert "recorded release revision does not match HEAD" in result.stderr
        assert all(" config --format json" in command for command in commands), commands
        return
    suffix = "ephemeral" if target == "up-ephemeral" else "prod"
    assert all(
        command.startswith(f"{_repository_root().name}-{suffix} ")
        for command in commands
        if " compose " in command
    ), commands
    assert any(" up -d " in command for command in commands), result.stderr
    database_start = next(
        index for index, command in enumerate(commands) if "up -d --no-build db" in command
    )
    failed_migration = next(
        index
        for index, command in enumerate(commands)
        if "run --rm --no-deps app python -m app.manage migrate" in command
    )
    assert database_start < failed_migration
    assert not any(command.endswith("up -d --no-build") for command in commands)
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


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
def test_prepare_rejects_mismatched_compose_database_credentials(
    environment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "private.env"
    env_file.write_text(
        "HOST_INGRESS=0\nLOCAL_TLS=0\n"
        "POSTGRES_USER=app\nPOSTGRES_PASSWORD=correct\nPOSTGRES_DB=app\n"
        "DATABASE_URL=postgresql://app:correct@db/app\n"
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$COMPOSE_MODEL"\n')
    docker.chmod(0o755)
    monkeypatch.setenv(
        "COMPOSE_MODEL",
        json.dumps(
            {
                "services": {
                    "backend": {
                        "environment": {
                            "DJANGO_SECRET_KEY": "test-only",
                            "DJANGO_ALLOWED_HOSTS": "127.0.0.1",
                            "DATABASE_URL": "postgresql://app:incorrect@db/app",
                        }
                    },
                    "db": {
                        "environment": {
                            "POSTGRES_USER": "app",
                            "POSTGRES_PASSWORD": "correct",
                            "POSTGRES_DB": "app",
                        }
                    },
                }
            }
        ),
    )
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "SCAFFOLD_PROFILE=react-vite",
            "SCAFFOLD_BACKUP_PROFILE=none",
            "HOST_INGRESS=0",
            f"ENV_FILE_{environment.upper()}={env_file}",
            f"DEPLOYMENT_STATE_DIR={tmp_path / 'state'}",
            f"prepare-{environment}",
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "DATABASE_URL does not match the database credentials" in result.stderr
    assert not (tmp_path / "state").exists()
