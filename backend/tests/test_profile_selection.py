from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from compose_test_settings import compose_test_settings


def _repository_root() -> Path:
    configured_root = os.getenv("REPO_DIR")
    if configured_root is not None:
        return Path(configured_root)
    return Path(__file__).resolve().parents[2]


def _make(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    with compose_test_settings(_repository_root(), *arguments) as configured:
        return subprocess.run(
            ["make", "--no-print-directory", *configured],
            cwd=_repository_root(),
            check=check,
            capture_output=True,
            text=True,
        )


def _committed_profiles() -> tuple[str, list[str]]:
    selector = (_repository_root() / "deploy/.env.common").read_text()
    selected_match = re.search(r"^SCAFFOLD_PROFILE\s*=\s*(\S+)\s*$", selector, re.MULTILINE)
    ci_match = re.search(r"^CI_PROFILES\s*=\s*(.+?)\s*$", selector, re.MULTILINE)
    assert selected_match is not None
    assert ci_match is not None
    return selected_match.group(1), ci_match.group(1).split()


def test_committed_profile_selects_its_make_and_ci_contracts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("SCAFFOLD_PROFILE", raising=False)
    monkeypatch.delenv("MAKEFLAGS", raising=False)
    selected_profile, ci_profiles = _committed_profiles()
    expected_compose = {
        "react-vite": "deploy/docker-compose.dev.yml",
        "server-rendered-django": "profiles/server-rendered-django/compose.yml",
    }

    assert selected_profile in ci_profiles
    inputs = (
        f"DEV_ENV_FILE={tmp_path / 'dev.env'}",
        f"PROD_ENV_FILE={tmp_path / 'prod.env'}",
    )
    metadata = json.loads(_make(*inputs, "profiles").stdout)
    assert metadata["selected"]["application"] == selected_profile
    assert metadata["selected"]["backup"] == "immutable-backup"
    assert metadata["validation"]["application"] == ci_profiles
    assert expected_compose[selected_profile] in _make(*inputs, "--dry-run", "setup").stdout


def test_unknown_profile_requires_its_own_implementation() -> None:
    result = _make("SCAFFOLD_PROFILE=missing", "SCAFFOLD_BACKUP_PROFILE=none", "help", check=False)

    assert result.returncode != 0
    assert "profiles/missing/profile.mk" in result.stderr


def test_changed_coverage_uses_shared_default_and_legacy_branch_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DIFF_BASE", raising=False)
    monkeypatch.delenv("MAKEFLAGS", raising=False)
    for profile in ("react-vite", "server-rendered-django"):
        selectors = [f"SCAFFOLD_PROFILE={profile}", "--dry-run", "coverage-in-container"]
        assert "--compare-branch=origin/main" in _make(*selectors).stdout
        legacy = _make(*selectors, "DIFF_BASE=origin/master").stdout
        assert "--compare-branch=origin/master" in legacy
        assert "--compare-branch=origin/main" not in legacy


def test_format_commands_use_container_tooling_and_one_configuration() -> None:
    for profile in ("react-vite", "server-rendered-django"):
        output = _make(f"SCAFFOLD_PROFILE={profile}", "--dry-run", "format", "format-check").stdout
        commands = [line for line in output.splitlines() if " ruff " in line]
        assert len(commands) == 3
        assert all(
            "docker compose" in command and "run --rm --no-deps" in command for command in commands
        )
        assert all("--config /workspace/backend/pyproject.toml" in command for command in commands)
        project = (
            "/app" if profile == "react-vite" else "/workspace/profiles/server-rendered-django"
        )
        assert all(f"uv run --project {project} ruff" in command for command in commands)
        assert "--fix ." in commands[0]
        assert "--check ." in commands[2]
        assert ("frontend corepack pnpm fmt-check" in output) == (profile == "react-vite")


def test_profile_configurations_apply_the_same_ruff_formatting() -> None:
    results = []
    for config in ("backend/pyproject.toml", "profiles/server-rendered-django/pyproject.toml"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "ruff",
                "format",
                "--config",
                config,
                "--stdin-filename",
                "example.py",
                "-",
            ],
            cwd=_repository_root(),
            input="def example( x:int): return x+1\n",
            capture_output=True,
            text=True,
            check=True,
        )
        results.append(result.stdout)
    assert results == ["def example(x: int):\n    return x + 1\n"] * 2


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("django_fails", [False, True])
def test_common_lint_runs_frontend_only_when_applicable_and_django_passes(
    profile: str, django_fails: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "lint.log"
    for tool, body in {
        "docker": (
            'case "$*" in *" frontend corepack pnpm lint --max-warnings 0")\n'
            '  echo frontend >> "$LINT_LOG"; exit 0 ;;\n'
            'esac\necho django >> "$LINT_LOG"\nexit "$DJANGO_LINT_STATUS"\n'
        ),
        "pnpm": 'echo host-pnpm >> "$LINT_LOG"\nexit 99\n',
    }.items():
        path = tmp_path / tool
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("LINT_LOG", str(log))
    monkeypatch.setenv("DJANGO_LINT_STATUS", str(int(django_fails)))
    result = _make(f"SCAFFOLD_PROFILE={profile}", "lint", check=False)
    assert (result.returncode != 0) == django_fails
    expected = ["django"]
    if profile == "react-vite" and not django_fails:
        expected.append("frontend")
    assert log.read_text().splitlines() == expected


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_ci_checks_source_without_starting_dev_services(profile: str) -> None:
    output = _make(f"SCAFFOLD_PROFILE={profile}", "--dry-run", "ci-ephemeral").stdout

    assert output.count("--no-deps --env DATABASE_URL= ") == 2
    assert "up-dev" not in output
    assert "down-dev" not in output
    assert "up-prod" not in output
    assert "coverage-in-container" in output
    assert ("diff-cover coverage/lcov.info" in output) == (profile == "react-vite")
    assert ("frontend corepack pnpm fmt-check" in output) == (profile == "react-vite")
    assert "scripts/ci_ephemeral.py" in output
    for target in ("setup", "check", "build", "image-check"):
        assert f"make {target}\n" in output
    assert "up-ephemeral HOST_INGRESS=" not in output
    assert "verify-ephemeral HOST_INGRESS=" not in output


@pytest.mark.parametrize(
    "failure",
    [
        "",
        "check",
        "image-check",
        "prepare-ephemeral",
        "down-ephemeral",
        "cancel",
        "up-ephemeral",
        "verify-ephemeral",
        "integration-test-ephemeral",
        "rm-ephemeral",
    ],
)
def test_ci_cleans_up_release_validation_and_reports_failure(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make = tmp_path / "record-make"
    log = tmp_path / "calls"
    make.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALL_LOG"\n'
        'if [ "$FAIL_TARGET" = cancel ] && [ "$1" = up-ephemeral ]; then kill -TERM "$PPID"; fi\n'
        '[ "$1" != "$FAIL_TARGET" ]\n'
    )
    make.chmod(0o755)
    monkeypatch.setenv("CALL_LOG", str(log))
    monkeypatch.setenv("FAIL_TARGET", failure)

    private = tmp_path / "dev.env"
    private.write_text("SCAFFOLD_PROFILE=server-rendered-django\nSCAFFOLD_BACKUP_PROFILE=none\n")
    result = _make(
        f"MAKE={make}",
        f"MAKE_COMMAND={make}",
        f"DEV_ENV_FILE={private}",
        "ci-ephemeral",
        check=False,
    )
    prepare = "prepare-ephemeral EXTRA_ARGS=--profile server-rendered-django --backup-profile none --host-ingress"
    cleanup = "rm-ephemeral CONFIRM=containers volumes deployment-state"
    expected = [
        "setup",
        "check",
        "build",
        "image-check",
        f"{prepare} 0",
        "up-ephemeral",
        "integration-test-ephemeral",
        "verify-ephemeral",
        "down-ephemeral",
        f"{prepare} 1",
        "up-ephemeral",
        "verify-ephemeral",
        cleanup,
    ]
    if failure:
        failed_target = "up-ephemeral" if failure == "cancel" else failure
        index = next(i for i, call in enumerate(expected) if call.split()[0] == failed_target)
        expected = expected[: index + 1]
        if index >= 4 and failure != "rm-ephemeral":
            expected.append(cleanup)
    assert log.read_text().splitlines() == expected
    assert (result.returncode != 0) == bool(failure)


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize("service", ["", "-db", "-backup", "-custom-service"])
@pytest.mark.parametrize("failure", ["", ".check-up", "down", "up"])
def test_restart_runs_preflight_down_and_up_in_order(
    environment: str, service: str, failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make = tmp_path / "record-make"
    log = tmp_path / "calls"
    make.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$CALL_LOG"\n[ "$1" != "$FAIL_TARGET" ]\n')
    make.chmod(0o755)
    monkeypatch.setenv("CALL_LOG", str(log))
    selector = f"{environment}{service}"
    failed_target = f"{failure}-{selector}" if failure else ""
    monkeypatch.setenv("FAIL_TARGET", failed_target)
    result = _make(f"MAKE={make}", f"restart-{selector}", check=False)

    expected = [f"{command}-{selector}" for command in (".check-up", "down", "up")]
    if failed_target:
        expected = expected[: expected.index(failed_target) + 1]
    assert log.read_text().splitlines() == expected
    assert (result.returncode != 0) == bool(failure)


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize("service", ["", "-db", "-backup", "-custom-service"])
def test_restart_preflight_uses_prepared_startup_inputs(
    environment: str, service: str, tmp_path: Path
) -> None:
    private = tmp_path / f"{environment}.env"
    manifest = tmp_path / "release.env"
    output = _make(
        "--dry-run",
        f".check-up-{environment}{service}",
        f"{environment.upper()}_ENV_FILE={private}",
        f"RELEASE_FILE={manifest}",
    ).stdout
    assert ("scripts/up_service.py" if service else "scripts/up.py") in output
    if service:
        assert f'"{service[1:]}" --check-only' in output
    assert f'--env-file "{private}"' in output
    assert "--check-only" in output
    assert (f'--manifest "{manifest}"' in output) == (environment != "dev")


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("python_fails", [False, True])
def test_typecheck_runs_frontend_only_when_applicable_and_python_passes(
    profile: str, python_fails: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "typecheck.log"
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\ncase "$*" in *" frontend corepack pnpm typecheck")\n'
        '  echo frontend >> "$TYPECHECK_LOG"; exit 0 ;;\n'
        'esac\necho python >> "$TYPECHECK_LOG"\nexit "$PYTHON_TYPECHECK_STATUS"\n'
    )
    docker.chmod(0o755)
    pnpm = tmp_path / "pnpm"
    pnpm.write_text('#!/bin/sh\necho host-pnpm >> "$TYPECHECK_LOG"\nexit 99\n')
    pnpm.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("TYPECHECK_LOG", str(log))
    monkeypatch.setenv("PYTHON_TYPECHECK_STATUS", str(int(python_fails)))
    result = _make(f"SCAFFOLD_PROFILE={profile}", "typecheck", check=False)
    assert (result.returncode != 0) == python_fails
    expected = ["python"]
    if profile == "react-vite" and not python_fails:
        expected.append("frontend")
    assert log.read_text().splitlines() == expected


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_setup_builds_development_dependencies(profile: str) -> None:
    output = _make(f"SCAFFOLD_PROFILE={profile}", "--dry-run", "setup").stdout

    assert " build\n" in output
    assert "pull --ignore-buildable --policy missing" in output
    assert " up " not in output
    assert ("setup-frontend-in-container" in output) == (profile == "react-vite")


def test_react_setup_and_ci_share_the_container_install() -> None:
    selectors = ("SCAFFOLD_PROFILE=react-vite", "HOST_UID=1234", "HOST_GID=2345", "--dry-run")
    setup = _make(*selectors, "setup-frontend").stdout
    ci = _make(*selectors, "coverage-frontend").stdout
    install = _make(*selectors, "setup-frontend-in-container").stdout

    assert "COVERAGE=1 setup-frontend-in-container test-frontend-in-container" in ci
    assert '--user "1234:2345" --env HOME=/tmp --env COREPACK_HOME=/tmp/corepack' in setup
    assert '--user "1234:2345" --env HOME=/tmp --env COREPACK_HOME=/tmp/corepack' in ci
    assert install.strip() == "corepack pnpm install --frozen-lockfile"


@pytest.mark.parametrize(
    "target",
    [
        "setup-frontend",
        "lint-frontend",
        "typecheck-frontend",
        "test-frontend",
        "test-frontend-in-container",
        "format-check-frontend",
        "coverage-frontend",
    ],
)
def test_server_rendered_profile_does_not_define_frontend_targets(target: str) -> None:
    result = _make("SCAFFOLD_PROFILE=server-rendered-django", "--dry-run", target, check=False)
    assert result.returncode != 0
    assert "No rule to make target" in result.stderr


def test_help_lists_commands_when_optional_makefiles_are_loaded() -> None:
    for profile in ("react-vite", "server-rendered-django"):
        for backup in ("immutable-backup", "none"):
            selectors = [f"SCAFFOLD_PROFILE={profile}", f"SCAFFOLD_BACKUP_PROFILE={backup}"]
            help_output = _make(*selectors, "help").stdout
            assert "up-prod" in help_output
            assert "prepare-prod" in help_output
            assert "\x1b[36msetup " in help_output
            assert "\x1b[36mprepare-ephemeral " in help_output
            assert "\x1b[36mintegration-test-ephemeral\x1b[0m" in help_output
            assert ("verify-backup-image" in help_output) == (backup != "none")
            assert help_output == _make(*selectors, "help-verbose").stdout
            assert help_output == _make(*selectors).stdout
            assert ("setup-frontend" in help_output) == (profile == "react-vite")


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_application_shells_and_production_migrations_are_shared(
    profile: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for environment in ("dev", "prod"):
        shell = _make(f"SCAFFOLD_PROFILE={profile}", "--dry-run", f"shell-{environment}").stdout
        assert "scripts/application_shell.py" in shell
        assert f'--env-file "deploy/.env.{environment}" shell' in shell
        console = _make(f"SCAFFOLD_PROFILE={profile}", "--dry-run", f"console-{environment}").stdout
        assert "scripts/application_shell.py" in console
        assert f'--env-file "deploy/.env.{environment}" console' in console
    fixture = tmp_path / "ephemeral.env"
    fixture.write_text(f"SCAFFOLD_PROFILE={profile}\nHOST_INGRESS=0\n")
    monkeypatch.delenv("MAKEFLAGS", raising=False)
    shell = _make("--dry-run", "shell-ephemeral", f"EPHEMERAL_ENV_FILE={fixture}").stdout
    assert "scripts/application_shell.py" in shell
    assert f'--env-file "{fixture}" shell' in shell
    console = _make("--dry-run", "console-ephemeral", f"EPHEMERAL_ENV_FILE={fixture}").stdout
    assert "scripts/application_shell.py" in console
    assert f'--env-file "{fixture}" console' in console
    for environment in ("dev", "prod", "ephemeral"):
        migration = _make(
            f"SCAFFOLD_PROFILE={profile}", "--dry-run", f"migrate-{environment}"
        ).stdout
        invocation = next(line for line in migration.splitlines() if "scripts/migrate.py" in line)
        invocation = migration[migration.index(invocation) :].replace("\\\n", " ")
        expected = ["--common-env-file", "--env-file"]
        if environment != "dev":
            expected.append("--manifest")
        assert shlex.split(invocation)[2::2] == expected


def test_ci_routes_profiles_without_duplicate_pr_push_runs() -> None:
    workflow = (_repository_root() / ".github/workflows/ci.yml").read_text()

    assert "branches: [main]" in workflow
    assert "make --no-print-directory profiles" in workflow
    assert ".validation.application" in workflow
    assert ".selected.application" in workflow
    assert "contains(needs.profile-selection.outputs.ci-profiles, 'react-vite')" in workflow
    assert (
        "contains(needs.profile-selection.outputs.ci-profiles, 'server-rendered-django')"
        in workflow
    )
    server_job = workflow.split("  server-rendered-profile:", 1)[1].split("\n  backend:", 1)[0]
    assert "make prepare-dev EXTRA_ARGS='--profile server-rendered-django'" in server_job
    assert "make ci-ephemeral" in server_job
    assert "> deploy/.env.common" not in server_job
    assert "make prepare-dev EXTRA_ARGS='--profile react-vite'" in workflow
    assert "run: make up-dev" not in workflow
    assert "SCAFFOLD_PROFILE:" not in server_job
    assert "pnpm" not in server_job
