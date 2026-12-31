from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from compose_test_settings import compose_test_settings


def _repository_root() -> Path:
    configured_root = os.getenv("REPO_DIR")
    if configured_root is not None:
        return Path(configured_root)
    return Path(__file__).resolve().parents[2]


def _script() -> str:
    return (_repository_root() / "profiles/immutable-backup/backup.sh").read_text()


def _operation(start: str, end: str) -> str:
    return _script().split(start, 1)[1].split(end, 1)[0]


def _make(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    with compose_test_settings(_repository_root(), *arguments) as configured:
        return subprocess.run(
            ["make", "--no-print-directory", "--dry-run", *configured],
            cwd=_repository_root(),
            check=check,
            capture_output=True,
            text=True,
        )


def _restore(*, database: str, confirmation: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ | {
        "BACKUP_RESTORE_CONFIRMATION": confirmation,
        "POSTGRES_DB": database,
        "POSTGRES_PASSWORD": "test-only",
        "POSTGRES_USER": "test-only",
        "RESTIC_PASSWORD": "test-only",
        "RESTIC_REPOSITORY": "test-only",
    }
    return subprocess.run(
        ["bash", "profiles/immutable-backup/backup.sh", "restore"],
        cwd=_repository_root(),
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )


def _fake_backup_commands(directory: Path) -> None:
    commands = {
        "createdb": """#!/bin/sh
if [ -n "${CREATE_ATTEMPT_FILE:-}" ]; then
  count="$(cat "${CREATE_ATTEMPT_FILE}" 2>/dev/null || printf '0')"
  count="$((count + 1))"
  printf '%s\n' "${count}" >"${CREATE_ATTEMPT_FILE}"
  if [ "${count}" = "1" ]; then
    echo 'database already exists' >&2
    exit 1
  fi
fi
""",
        "dropdb": "#!/bin/sh\nexit 0\n",
        "flock": "#!/bin/sh\nexit 0\n",
        "pg_restore": "#!/bin/sh\ncat >/dev/null\n",
        "psql": "#!/bin/sh\nexit 0\n",
        "restic": """#!/bin/sh
if [ -n "${RESTIC_LOG:-}" ]; then printf '%s\\n' "$*" >>"$RESTIC_LOG"; fi
case "$1" in
  cat) exit 0 ;;
  backup) printf '%s\\n' '{"message_type":"summary","snapshot_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}' ;;
  dump) printf 'fake custom dump' ;;
  *) exit 0 ;;
esac
""",
    }
    directory.mkdir()
    for name, contents in commands.items():
        command = directory / name
        command.write_text(contents)
        command.chmod(0o755)


def _verification_environment(fake_bin: Path, status: Path) -> dict[str, str]:
    return os.environ | {
        "BACKUP_DATABASE_BACKEND": "postgresql",
        "BACKUP_STATUS_DIR": str(status),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "POSTGRES_DB": "app",
        "POSTGRES_PASSWORD": "test-only",
        "POSTGRES_USER": "test-only",
        "RESTIC_PASSWORD": "test-only",
        "RESTIC_REPOSITORY": "test-only",
    }


def test_backup_script_has_valid_bash_syntax() -> None:
    subprocess.run(
        ["bash", "-n", "profiles/immutable-backup/backup.sh"],
        cwd=_repository_root(),
        check=True,
    )


def test_backup_is_custom_format_and_validated_before_success() -> None:
    backup = _operation("backup_once()", "verify_restore()")
    stream = _operation("backup_stream()", "backup_once()")

    assert "backup_stream" in backup
    assert "pg_dump" in stream
    assert "--format custom" in stream
    assert backup.index("restic check") < backup.index("record_latest_snapshot")
    assert (
        backup.index("--prune")
        < backup.index("copy_repository")
        < backup.index("record_latest_snapshot")
    )


@pytest.mark.skipif(shutil.which("flock") is None, reason="Requires the worker's flock utility")
def test_worker_lock_is_released_when_owner_is_killed(tmp_path: Path) -> None:
    script = _script().split('case "${1:-watch}" in', 1)[0]
    env = _verification_environment(tmp_path, tmp_path)
    owner = subprocess.Popen(
        ["bash", "-c", script + "lock_worker || exit 1; echo ready; read -r line"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    with owner:
        try:
            assert owner.stdout is not None and owner.stdout.readline() == "ready\n"
            check = ["bash", "-c", script + "lock_worker"]
            busy = subprocess.run(check, env=env, capture_output=True, text=True, timeout=5)
            assert busy.returncode != 0 and "worker lock" in busy.stderr
        finally:
            owner.kill()
    subprocess.run(check, env=env, check=True, timeout=5)


@pytest.mark.parametrize("blocked", ["worker", "working", "publication", "active", ""])
def test_worker_handles_repository_locks_before_copy(tmp_path: Path, blocked: str) -> None:
    fake_bin = tmp_path / "bin"
    _fake_backup_commands(fake_bin)
    log = tmp_path / "restic.log"
    publication = tmp_path / "publication"
    publication.mkdir()
    (publication / "config").touch()
    (fake_bin / "flock").write_text('#!/bin/sh\n[ "$1" = -n ] && [ "$BLOCKED" != worker ]\n')
    (fake_bin / "restic").write_text(
        '#!/bin/sh\necho "$*" >> "$RESTIC_LOG"\n'
        'case "$*" in\n'
        '  "-r test-only unlock") [ "$BLOCKED" != working ] || exit 7 ;;\n'
        '  "-r $BACKUP_PUBLICATION_REPOSITORY unlock") [ "$BLOCKED" != publication ] || exit 8 ;;\n'
        '  "-r $BACKUP_PUBLICATION_REPOSITORY copy "*) exit 0 ;;\n'
        '  "-r $BACKUP_PUBLICATION_REPOSITORY check --retry-lock 30s") [ "$BLOCKED" != active ] || exit 11 ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    script = _script().split('case "${1:-watch}" in', 1)[0]
    script += """
open_repository() { return 0; }
lock_worker || exit "$?"
initialize_repository || exit "$?"
copy_repository
"""
    result = subprocess.run(
        ["bash", "-c", script],
        env=_verification_environment(fake_bin, tmp_path)
        | {
            "RESTIC_LOG": str(log),
            "BACKUP_PUBLICATION_REPOSITORY": str(publication),
            "BLOCKED": blocked,
        },
        capture_output=True,
        text=True,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    if blocked == "worker":
        assert result.returncode != 0 and "worker lock" in result.stderr
        assert not calls
        return
    assert result.returncode == {"working": 7, "publication": 8, "active": 11, "": 0}[blocked]
    assert calls[0] == "-r test-only unlock"
    if blocked != "working":
        assert calls[1] == f"-r {publication} unlock"
    if blocked in ("active", ""):
        assert calls[2].startswith(f"-r {publication} copy ")
        assert calls[3:] == [f"-r {publication} check --retry-lock 30s"]
    else:
        assert not any(" copy " in call for call in calls)


@pytest.mark.parametrize("copy_status", [0, 23])
def test_backup_reports_exact_snapshot_only_after_copy(tmp_path: Path, copy_status: int) -> None:
    fake_bin = tmp_path / "bin"
    _fake_backup_commands(fake_bin)
    dump = fake_bin / "pg_dump"
    dump.write_text("#!/bin/sh\nexit 0\n")
    dump.chmod(0o755)
    previous_tag = f"rollback:{'a' * 32}"
    new_tag = f"rollback:{'b' * 32}"
    restic_log = tmp_path / "restic.log"
    if not shutil.which("jq"):
        jq = fake_bin / "jq"
        jq.write_text(
            "#!/usr/bin/env python\n"
            "import json, sys\n"
            "print(json.loads(list(sys.stdin)[-1])['snapshot_id'])\n"
        )
        jq.chmod(0o755)
    script = _script().split('case "${1:-watch}" in', 1)[0]
    script += """
initialize_repository() { return 0; }
copy_repository() { return "$COPY_STATUS"; }
record_latest_snapshot() { :; }
backup_once || exit "$?"
unset BACKUP_ROLLBACK_TAG BACKUP_PREVIOUS_ROLLBACK_TAG
backup_once >/dev/null
"""
    result = subprocess.run(
        ["bash", "-c", script],
        env=_verification_environment(fake_bin, tmp_path)
        | {
            "COPY_STATUS": str(copy_status),
            "BACKUP_RELEASE_REVISION": "a" * 40,
            "BACKUP_BACKEND_IMAGE": "sha256:" + "b" * 64,
            "BACKUP_ROLLBACK_TAG": new_tag,
            "BACKUP_PREVIOUS_ROLLBACK_TAG": previous_tag,
            "RESTIC_LOG": str(restic_log),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == copy_status, result.stderr
    expected = (
        f"BACKUP_SNAPSHOT_REVISION={'a' * 40}\nBACKUP_SNAPSHOT_ID={'a' * 64}\n"
        if copy_status == 0
        else ""
    )
    assert result.stdout == expected
    assert (tmp_path / "rollback-tags").read_text().splitlines() == [previous_tag, new_tag]
    operations = restic_log.read_text()
    assert f"--tag postgres-rollback --tag {new_tag}" in operations
    protections = f"--keep-tag {previous_tag} --keep-tag {new_tag} --prune"
    assert operations.count(protections) == (2 if copy_status == 0 else 1)

    if copy_status:
        return
    git = fake_bin / "git"
    git.write_text('#!/bin/sh\nprintf "%040d\\n" 2\n')
    git.chmod(0o755)
    worker = _repository_root() / "profiles/immutable-backup/backup.sh"
    env = _verification_environment(fake_bin, tmp_path) | {"RESTIC_LOG": str(restic_log)}
    identity = {"BACKUP_RELEASE_REVISION": "a" * 40, "BACKUP_BACKEND_IMAGE": "sha256:" + "b" * 64}
    scheduled = script.split("backup_once ||", 1)[0] + "backup_once scheduled"
    for args, revision in [([], "a" * 40), (["/git"], f"{2:040d}")]:
        subprocess.run(
            ["bash", str(worker), "record-release", *args], env=env | identity, check=True
        )
        restic_log.unlink()
        subprocess.run(["bash", "-c", scheduled], env=env | {"COPY_STATUS": "0"}, check=True)
        assert (
            f"--tag release-revision:{revision} --tag release-identity:" in restic_log.read_text()
        )
    manual = scheduled.removesuffix("scheduled")
    restic_log.unlink()
    # The database revision predates the incoming checkout, even without a live backend.
    capture = subprocess.run(
        ["bash", "-c", manual],
        env=env | {"BACKUP_RELEASE_REVISION": "a" * 40, "COPY_STATUS": "0"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert f"BACKUP_SNAPSHOT_REVISION={'a' * 40}" in capture.stdout
    assert "--tag release-identity:" in restic_log.read_text()
    subprocess.run(["bash", str(worker), "pause"], env=env, check=True)
    restic_log.unlink()
    result = subprocess.run(
        ["bash", "-c", manual],
        env=env | identity | {"COPY_STATUS": "0", "BACKUP_ROLLBACK_TAG": "rollback:" + "d" * 32},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "BACKUP_SNAPSHOT_REVISION=unknown" in result.stdout
    uncertain = restic_log.read_text()
    assert "--tag release-revision:unknown" in uncertain
    assert "release-identity:" not in uncertain
    assert "--tag rollback:" not in uncertain
    assert protections in uncertain
    assert (tmp_path / "rollback-tags").read_text().splitlines() == [previous_tag, new_tag]


def test_verification_uses_and_removes_an_isolated_database() -> None:
    creation = _operation("create_verification_database()", "verify_restore()")
    verification = _operation("verify_restore()", "list_snapshots()")

    assert "/dev/urandom" in creation
    assert 'candidate="backup_restore_verify_${suffix}"' in creation
    assert "for attempt in 1 2 3 4 5" in creation
    assert creation.index("createdb") < creation.index('VERIFICATION_DB="${candidate}"')
    assert "$$" not in creation
    assert verification.index("create_verification_database") < verification.index("pg_restore")
    assert verification.index("pg_restore") < verification.index(
        'command "SELECT current_database()"'
    )
    assert verification.index('record_success "last-restore-verification"') < (
        verification.rindex("cleanup")
    )
    assert "dropdb" in verification
    assert "trap cleanup EXIT INT TERM" in verification


def test_concurrent_verifications_use_distinct_database_safe_names(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    _fake_backup_commands(fake_bin)
    processes = [
        subprocess.Popen(
            ["bash", "profiles/immutable-backup/backup.sh", "verify"],
            cwd=_repository_root(),
            env=_verification_environment(fake_bin, tmp_path / f"status-{index}"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for index in range(2)
    ]
    results = [process.communicate(timeout=10) for process in processes]
    names = []
    for process, (stdout, stderr) in zip(processes, results, strict=True):
        assert process.returncode == 0, stderr
        match = re.search(r"backup_restore_verify_[0-9a-f]{24}", stdout)
        assert match is not None
        names.append(match.group())

    assert len(set(names)) == 2


def test_verification_database_creation_retries_without_cleaning_collision(
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "bin"
    attempts = tmp_path / "attempts"
    _fake_backup_commands(fake_bin)
    environment = _verification_environment(fake_bin, tmp_path / "status")
    environment["CREATE_ATTEMPT_FILE"] = str(attempts)

    result = subprocess.run(
        ["bash", "profiles/immutable-backup/backup.sh", "verify"],
        cwd=_repository_root(),
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert attempts.read_text().strip() == "2"


def test_restore_validates_download_before_replacing_database() -> None:
    restore = _operation("restore_database()", "watch()")

    assert restore.index("pg_restore --list") < restore.index("dropdb")
    assert "BACKUP_RESTORE_CONFIRMATION" in restore
    assert "restore-production-database" in restore
    assert "postgres|template0|template1" in restore


def test_restore_requires_exact_confirmation_and_rejects_reserved_databases() -> None:
    refused = _restore(database="app", confirmation="restore-prod")
    reserved = _restore(database="template1", confirmation="restore-production-database")

    assert refused.returncode != 0
    assert "without confirmation" in refused.stderr
    assert reserved.returncode != 0
    assert "reserved PostgreSQL database template1" in reserved.stderr


def test_non_backup_operations_never_initialize_repository() -> None:
    for start, end in (
        ("verify_restore()", "list_snapshots()"),
        ("list_snapshots()", "restore_database()"),
        ("restore_database()", "watch()"),
    ):
        operation = _operation(start, end)
        assert "require_repository" in operation
        assert "initialize_repository" not in operation

    inspection = _operation("inspect_repository()", "initialize_repository()")
    assert "open_repository" in inspection
    assert "initialize_repository" not in inspection


def test_repository_access_is_bounded_and_actionable() -> None:
    opening = _operation("open_repository()", "require_repository()")

    assert "for attempt in 1 2 3" in opening
    assert "after 3 attempts" in opening
    assert "RESTIC_PASSWORD" in opening
    assert "RESTIC_REPOSITORY" in opening
    assert "provider credentials" in opening


def test_backup_freshness_comes_from_latest_recoverable_snapshot() -> None:
    freshness = _operation("record_latest_snapshot()", "inspect_repository()")

    assert "restic snapshots --latest 1 --json" in freshness
    assert '--host "${BACKUP_HOST}"' in freshness
    assert '--tag "${BACKUP_TAG}"' in freshness
    assert "date --date" in freshness
    assert 'record_timestamp "last-backup" "${snapshot_timestamp}"' in freshness
    assert 'record_unavailable "last-backup"' in freshness


def test_worker_schedules_backup_verification_and_repository_inspection() -> None:
    worker = _operation("watch()", 'case "${1:-watch}"')

    assert "backup_once" in worker
    assert "verify_restore" in worker
    assert "inspect_repository" in worker
    assert "BACKUP_INTERVAL_SECONDS" in worker
    assert "BACKUP_INSPECTION_INTERVAL_SECONDS" in worker


def test_active_make_targets_dispatch_through_selected_backup_container() -> None:
    for primary_profile in ("react-vite", "server-rendered-django"):
        common = (
            f"SCAFFOLD_PROFILE={primary_profile}",
            "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
        )
        backup = _make(*common, "backup-prod").stdout
        verification = _make(*common, "backup-test-prod").stdout
        snapshots = _make(*common, "snapshots-prod").stdout

        assert "scripts/snapshots.py" in snapshots
        assert "scripts/backup.py" in backup
        assert "--manifest" in backup
        assert "build-backup-image" not in backup
        assert "docker build" not in backup
        assert "scripts/backup_test.py" in verification
        assert "--manifest" in verification
        assert "build-backup-image" not in verification


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_development_backup_uses_shared_worker_and_separate_store(
    profile: str, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env.dev"
    env_file.write_text("DEV_COMPOSE_PROFILES=--profile backup\nBACKUP_PASSWORD=test-only\n")
    result = _make(
        f"SCAFFOLD_PROFILE={profile}",
        "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
        "PROJECT_NAME=dev-scaffold",
        f"DEV_ENV_FILE={env_file}",
        "backup-dev",
        "snapshots-dev",
    ).stdout
    assert f'--env-file "{env_file}"' in result
    assert "BACKUP_PASSWORD=test-only" not in result
    assert "scripts/snapshots.py" in result
    assert "scripts/backup.py" in result
    assert "COMPOSE_PROJECT_NAME=dev-scaffold-prod" not in result


@pytest.mark.parametrize(
    ("environment", "selection", "failure"),
    [
        ("dev", False, ""),
        ("prod", False, ""),
        ("ephemeral", False, ""),
        ("prod", True, ""),
        ("prod", True, "untagged"),
        ("prod", True, "conflicting"),
        ("prod", True, "repository"),
        ("prod", True, "empty"),
        ("prod", True, "project"),
    ],
)
def test_snapshots_read_prepared_repository_and_select_newest(
    environment: str, selection: bool, failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        "SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
        "POSTGRES_HOST=db\nDEV_COMPOSE_PROFILES=--profile backup\n"
    )
    dev = tmp_path / "dev.env" if environment == "dev" else tmp_path / "other-dev.env"
    if failure == "project":
        dev.write_text(f"COMPOSE_PROJECT_NAME=tenant-{environment}\n")
    records = [
        {
            "id": "a" * 64,
            "time": "2026-01-02T12:00:00+03:00",
            "tags": [
                "release-revision:" + "c" * 40,
                "release-identity:" + "d" * 64,
            ],
        },
        {
            "id": "b" * 64,
            "time": "2026-01-02T10:00:00Z",
            "tags": [
                "release-revision:" + "e" * 40,
                "release-identity:" + "f" * 64,
            ],
        },
    ]
    if failure == "untagged":
        records[1]["tags"] = []
    if failure == "conflicting":
        records[1]["tags"] = [
            "release-revision:" + "e" * 40,
            "release-identity:" + "f" * 64,
            "release-revision:" + "c" * 40,
        ]
    if failure == "empty":
        records = []
    log = tmp_path / "calls"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$COMPOSE_PROJECT_NAME $*" >> "$CALL_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        '  *"restic snapshots --no-lock --json"*) [ "$FAILURE" != repository ] && printf "%s\\n" "$SNAPSHOTS" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    docker.chmod(0o755)
    make = tmp_path / "record-make"
    make.write_text(
        "#!/bin/sh\n"
        'if [ "$3" = build-backup-image ]; then shift 2; printf "%s\\n" "$*" >> "$CALL_LOG"; else exec make "$@"; fi\n'
    )
    make.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("CALL_LOG", str(log))
    monkeypatch.setenv("FAILURE", failure)
    monkeypatch.setenv("SNAPSHOTS", json.dumps(records))
    monkeypatch.setenv(
        "COMPOSE_JSON",
        json.dumps(
            {
                "services": {
                    "backup": {
                        "user": "10001:20",
                        "environment": {
                            "POSTGRES_USER": "app",
                            "POSTGRES_DB": "app",
                            "POSTGRES_PASSWORD": "fake",
                            "RESTIC_REPOSITORY": "/backups",
                            "RESTIC_PASSWORD": "fake",
                        },
                    }
                }
            }
        ),
    )
    output = tmp_path / "recovery.env"
    output.write_text("stale")
    result = subprocess.run(
        [
            "make",
            f"snapshots-{environment}",
            f"MAKE_COMMAND={make}",
            f"DEV_ENV_FILE={dev}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={tmp_path / 'missing-release.env'}",
            *(["SELECT=newest", f"ENV_FILE={output}"] if selection else []),
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    if failure == "project":
        assert not log.exists() and not output.exists()
        return
    calls = log.read_text().splitlines()
    assert len(calls) == 3
    assert calls[0].startswith(f"tenant-{environment} compose ")
    assert calls[1].startswith("build-backup-image ")
    assert (
        "run --rm --no-deps --pull never --entrypoint sh backup -ec restic snapshots --no-lock --json"
        in calls[2]
    )
    assert str(private) in calls[2]
    assert "missing-release.env" not in calls[2]
    if selection:
        if failure:
            assert not output.exists()
        else:
            assert (
                output.read_text()
                == f"export BACKUP_SNAPSHOT={'b' * 64}\nexport RELEASE_REVISION={'e' * 40}\n"
            )
            assert output.stat().st_mode & 0o777 == 0o600
    else:
        assert "a" * 64 in result.stdout and "b" * 64 in result.stdout
        assert "e" * 40 in result.stdout
        assert output.read_text() == "stale"


@pytest.mark.parametrize(
    ("environment", "command"),
    [
        ("dev", "backup"),
        ("prod", "backup"),
        ("ephemeral", "backup"),
        ("dev", "backup-test"),
        ("prod", "backup-test"),
        ("ephemeral", "backup-test"),
        ("dev", "inspect-backup"),
        ("prod", "inspect-backup"),
        ("ephemeral", "inspect-backup"),
    ],
)
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize("enabled", [False, True])
def test_backup_uses_prepared_runtime(
    environment: str,
    profile: str,
    enabled: bool,
    command: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repository_root()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    running = "b" * 40
    image = "sha256:" + "a" * 64
    application = "backend" if profile == "react-vite" else "app"
    private = tmp_path / "runtime.env"
    private.write_text(
        f"PROJECT_NAME=backup-test\nSCAFFOLD_PROFILE={profile}\n"
        f"COMPOSE_PROJECT_NAME=backup-test-{environment}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        f"SCAFFOLD_BACKUP_PROFILE={'immutable-backup' if enabled or environment == 'dev' else 'none'}\n"
        f"DEV_COMPOSE_PROFILES={'--profile backup' if enabled else ''}\n"
        "POSTGRES_HOST=db\n"
    )
    manifest = tmp_path / "release.env"
    manifest.write_text(f"RELEASE_REVISION={head}\nRELEASE_BACKUP_IMAGE={image}\n")
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$COMPOSE_PROJECT_NAME $*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        f'  *"ps -q {application}") echo running-app ;;\n'
        f'  *"{{{{.Image}}}}"*) echo {image} ;;\n'
        f'  *"{{{{json .Config.Env}}}}"*) echo \'["RELEASE_REVISION={running}"]\' ;;\n'
        '  *"backup scaffold-backup once") printf "BACKUP_SNAPSHOT_ID=%064d\\n" 1 ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    services: dict[str, dict[str, object]] = {"db": {}, application: {}}
    if enabled:
        services.update(
            backup={
                "user": "10001:20",
                "environment": {
                    "POSTGRES_USER": "app",
                    "POSTGRES_DB": "app",
                    "POSTGRES_PASSWORD": "fake",
                    "RESTIC_REPOSITORY": "/backups",
                    "RESTIC_PASSWORD": "fake",
                },
            }
        )
    monkeypatch.setenv("COMPOSE_JSON", json.dumps({"services": services}))
    result = subprocess.run(
        [
            "make",
            f"{command}-{environment}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (enabled or command == "backup"), result.stderr
    calls = log.read_text()
    assert f"backup-test-{environment} compose " in calls
    assert (str(manifest) in calls) == (environment != "dev")
    if enabled:
        operation = {
            "backup": "backup scaffold-backup once",
            "backup-test": "backup scaffold-backup verify",
            "inspect-backup": "backup inspect",
        }[command]
        if command == "inspect-backup":
            assert calls.index("backup-init") < calls.index(operation)
            assert "up -d --wait" not in calls
        else:
            assert calls.index("up -d --wait --no-build --pull never backup") < calls.index(
                "exec -T"
            )
            assert calls.index("exec -T") < calls.index(operation)
            assert "run --rm" not in calls
        if command == "backup":
            assert f"BACKUP_RELEASE_REVISION={head if environment == 'dev' else running}" in calls
            assert f"BACKUP_BACKEND_IMAGE={image}" in calls
            assert "BACKUP_SNAPSHOT_ID=" in result.stdout
        else:
            assert "backup scaffold-backup once" not in calls
            assert "BACKUP_RELEASE_REVISION=" not in calls
    else:
        assert "Backups are disabled" in result.stdout + result.stderr
        if environment == "dev" and command == "backup":
            assert "DEV_COMPOSE_PROFILES=--profile backup" in result.stdout
            assert "BACKUP_PASSWORD" in result.stdout
            assert "make prepare-dev, make setup, then make up-dev" in result.stdout
        assert "backup-init" not in calls
        assert "backup scaffold-backup once" not in calls
        assert "backup scaffold-backup verify" not in calls
        assert "backup inspect" not in calls


@pytest.mark.parametrize(
    ("target", "source", "project", "diagnostic"),
    [
        ("dev", "release", "tenant-dev", "requires a release manifest"),
        ("prod", "checkout", "tenant-prod", "does not accept a release manifest"),
        ("prod", "", "tenant-prod", "Missing or invalid APPLICATION_SOURCE"),
        ("prod", "release", "", "Missing or invalid COMPOSE_PROJECT_NAME"),
    ],
)
def test_backup_rejects_inconsistent_prepared_runtime(
    target: str,
    source: str,
    project: str,
    diagnostic: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = tmp_path / "runtime.env"
    private.write_text(f"APPLICATION_SOURCE={source}\nCOMPOSE_PROJECT_NAME={project}\n")
    manifest = tmp_path / "release.env"
    manifest.touch()
    docker = tmp_path / "docker"
    log = tmp_path / "docker.log"
    docker.write_text(f"#!/bin/sh\ntouch '{log}'\nexit 1\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    result = subprocess.run(
        [
            "make",
            f"backup-{target}",
            f"{target.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert diagnostic in result.stderr
    assert not log.exists()


def test_setup_builds_and_up_dev_checks_the_configured_backup_image(tmp_path: Path) -> None:
    common = ("SCAFFOLD_PROFILE=server-rendered-django", "SCAFFOLD_BACKUP_PROFILE=immutable-backup")
    env_file = tmp_path / ".env.dev"
    env_file.write_text("DEV_COMPOSE_PROFILES=--profile backup\nBACKUP_PASSWORD=test-only\n")
    enabled = _make(*common, f"DEV_ENV_FILE={env_file}", "up-dev").stdout
    setup = _make(*common, f"DEV_ENV_FILE={env_file}", "setup").stdout
    env_file.write_text("DEV_COMPOSE_PROFILES=\n")
    disabled = _make(*common, f"DEV_ENV_FILE={env_file}", "setup").stdout
    assert "profiles/immutable-backup/development.compose.yml" in setup
    assert "scripts/up.py" in enabled
    assert "docker build -f profiles/immutable-backup/Dockerfile" not in enabled
    assert "docker build -f profiles/immutable-backup/Dockerfile" in setup
    assert "-backup:dev" in setup
    assert "--profile backup" in setup
    assert "profiles/immutable-backup/development.compose.yml" not in disabled
    assert f' --env-file "{env_file}"' in disabled


@pytest.mark.skipif(shutil.which("docker") is None, reason="Needs the Docker Compose client")
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_development_backup_renders_the_publication_mount(profile: str, tmp_path: Path) -> None:
    env_file = tmp_path / ".env.dev"
    publication = tmp_path / "publication"
    env_file.write_text(
        f"SCAFFOLD_PROFILE={profile}\n"
        "POSTGRES_HOST=db\n"
        "DEV_COMPOSE_PROFILES=--profile backup\n"
        "BACKUP_RUNTIME_GID=10001\n"
        f'BACKUP_PUBLICATION_PATH="{publication}"\n'
    )
    model = subprocess.check_output(
        [
            "make",
            "--no-print-directory",
            f"SCAFFOLD_PROFILE={profile}",
            "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
            "PROJECT_NAME=dev-scaffold",
            f"DEV_ENV_FILE={env_file}",
            ".dev-compose-config",
        ],
        cwd=_repository_root(),
        text=True,
    )
    backup = json.loads(model)["services"]["backup"]
    assert backup["image"] == "local/dev-scaffold-dev-backup:dev"
    assert backup["environment"]["BACKUP_PUBLICATION_REPOSITORY"] == "/publication"
    assert any(
        mount["source"] == str(publication) and mount["target"] == "/publication"
        for mount in backup["volumes"]
    )


@pytest.mark.parametrize(
    ("profile", "service"), [("react-vite", "backend"), ("server-rendered-django", "app")]
)
def test_prepare_dev_creates_and_preserves_private_config_with_backups_off(
    profile: str, service: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    fake_docker = tmp_path / "docker"
    model = {
        "name": "dev-scaffold-dev",
        "services": {
            service: {
                "environment": {
                    "POSTGRES_HOST": "db",
                    "DJANGO_SECRET_KEY": "dev",
                    "DJANGO_ALLOWED_HOSTS": "*",
                    "POSTGRES_USER": "app",
                    "POSTGRES_PASSWORD": "app",
                    "POSTGRES_DB": "app",
                }
            },
            "db": {
                "environment": {
                    "POSTGRES_USER": "app",
                    "POSTGRES_PASSWORD": "app",
                    "POSTGRES_DB": "app",
                }
            },
        },
    }
    fake_docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *"config --environment") cat "$3" ;;\n'
        "  *\"config --format json\") printf '%s\\n' "
        f"'{json.dumps(model)}' ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    fake_docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    env_file = tmp_path / ".env.dev"
    command = ["make", f"SCAFFOLD_PROFILE={profile}", f"DEV_ENV_FILE={env_file}", "prepare-dev"]
    run = subprocess.run(command, cwd=_repository_root(), capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    prepared = env_file.read_text()
    assert "DEV_COMPOSE_PROFILES=\n" in prepared
    assert "COMPOSE_PROJECT_NAME=dev-scaffold-dev\n" in prepared
    assert "APPLICATION_SOURCE=checkout\n" in prepared
    assert "REQUIRE_RELEASE_VALIDATION=0\n" in prepared
    state = tmp_path.resolve() / "state/dev-scaffold" / _repository_root().name / "dev"
    assert f'DEPLOYMENT_STATE_PATH="{state}"\n' in prepared
    assert state.is_dir()
    assert prepared.count("BACKUP_PUBLICATION_PATH=") == 1
    assert 'dev-scaffold-dev/backups-publication"' in prepared
    assert env_file.stat().st_mode & 0o777 == 0o600

    existing = (
        "DEV_COMPOSE_PROFILES=\nPOSTGRES_HOST=db\nHOST_INGRESS=0\nLOCAL_TLS=0\nBACKUP_PASSWORD=preserve-me\n"
        f"BACKUP_PUBLICATION_PATH={tmp_path}/publication\n"
    )
    env_file.write_text(existing)
    repeat = subprocess.run(command, cwd=_repository_root(), capture_output=True, text=True)
    assert repeat.returncode == 0, repeat.stderr
    assert (
        env_file.read_text() == existing + f'\nDEPLOYMENT_STATE_PATH="{state}"\n'
        "\nCOMPOSE_PROJECT_NAME=dev-scaffold-dev\n\nAPPLICATION_SOURCE=checkout\n\nREQUIRE_RELEASE_VALIDATION=0\n"
        '\nVERIFY_ROUTE="local-http"\n\nHTTP_PORT=8080\n'
    )
    assert "preserve-me" not in repeat.stdout


def test_prepare_dev_selects_postgres_for_backups_without_writing_a_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_docker = tmp_path / "docker"
    fake_docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *"config --environment") cat "$3" ;;\n'
        '  *"deploy/docker-compose.dev-postgres.yml"*"config --format json")\n'
        '    printf \'%s\\n\' \'{"services":{"backend":{"environment":{"POSTGRES_HOST":"db","DJANGO_SECRET_KEY":"dev","DJANGO_ALLOWED_HOSTS":"*"}},"db":{"environment":{}}}}\' ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    fake_docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    env_file = tmp_path / ".env.dev"
    env_file.write_text(
        f"POSTGRES_HOST=db\nDEV_COMPOSE_PROFILES=--profile backup\nBACKUP_PUBLICATION_PATH={tmp_path}/publication\n"
    )
    result = subprocess.run(
        ["make", "SCAFFOLD_PROFILE=react-vite", f"DEV_ENV_FILE={env_file}", "prepare-dev"],
        cwd=_repository_root(),
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Missing required production input: POSTGRES_USER" in result.stderr
    assert "DATABASE_URL" not in env_file.read_text()


def test_react_can_use_postgres_without_backups(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.dev"
    env_file.write_text("POSTGRES_HOST=db\n")
    common = (
        "--dry-run",
        "SCAFFOLD_PROFILE=react-vite",
        f"DEV_ENV_FILE={env_file}",
        ".dev-compose-config",
    )
    enabled = _make(*common).stdout
    env_file.write_text("SQLITE_PATH=db.sqlite3\n")
    disabled = _make(*common).stdout
    assert "-f deploy/docker-compose.dev-postgres.yml" in enabled
    assert "immutable-backup/development.compose.yml" not in enabled
    assert "-f deploy/docker-compose.dev-postgres.yml" not in disabled


@pytest.mark.parametrize("dependency", ["ready", "db", "init"])
@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize("operation", ["up", "restart"])
def test_up_backup_leaves_other_services_alone(
    dependency: str,
    environment: str,
    operation: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _repository_root()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    image = "sha256:" + "a" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={revision}\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\nRELEASE_BACKUP_IMAGE={image}\n"
    )
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        '  *"config --no-interpolate --services") echo backup ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"ps -q db") [ "$DEPENDENCY" = db ] || echo db-container ;;\n'
        '  *"ps --all -q backup-init") [ "$DEPENDENCY" = init ] || echo init-container ;;\n'
        "  container*db-container) echo healthy ;;\n"
        "  container*init-container) echo exited:0 ;;\n"
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("DEPENDENCY", dependency)
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    backup_image = f"local/tenant-{environment}-backup:dev" if environment == "dev" else image
    database = {"POSTGRES_USER": "app", "POSTGRES_PASSWORD": "fake", "POSTGRES_DB": "app"}
    monkeypatch.setenv(
        "COMPOSE_JSON",
        json.dumps(
            {
                "services": {
                    "backend": {
                        "image": image,
                        "environment": {
                            "RELEASE_REVISION": revision,
                            "DJANGO_SECRET_KEY": "test-key",
                            "DJANGO_ALLOWED_HOSTS": "127.0.0.1",
                            **database,
                            "POSTGRES_HOST": "db",
                        },
                    },
                    "nginx": {
                        "image": image,
                        "ports": [{"host_ip": "127.0.0.1", "published": "18080"}],
                    },
                    "db": {"image": "test/db@" + image, "environment": database},
                    "backup": {
                        "image": backup_image,
                        "user": "10001:20",
                        "environment": {
                            **database,
                            "RESTIC_REPOSITORY": "/backups",
                            "RESTIC_PASSWORD": "fake",
                        },
                    },
                    "backup-init": {"image": backup_image},
                }
            }
        ),
    )
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        "SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
        "POSTGRES_HOST=db\nDEV_COMPOSE_PROFILES=--profile backup\n"
    )
    result = subprocess.run(
        [
            "make",
            f"{operation}-{environment}-backup",
            "SCAFFOLD_PROFILE=react-vite",
            "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (dependency == "ready"), result.stderr
    calls = log.read_text().splitlines()
    last_env = private if environment == "dev" else manifest
    compose_calls = [
        call.split(f"--env-file {last_env} ", 1)[1]
        for call in calls
        if call.startswith("compose ") and f"--env-file {last_env} " in call
    ]
    assert [call for call in compose_calls if call.startswith("up ")] == (
        ["up -d --wait --no-deps --no-build --pull never backup"] if dependency == "ready" else []
    )
    assert all(not call.startswith(("build ", "run ", "pull ")) for call in compose_calls)
    stop_command = f"compose --project-name tenant-{environment} stop backup"
    if operation == "restart" and dependency == "ready":
        assert calls.count(stop_command) == 1
        assert calls.index(stop_command) < next(
            index for index, call in enumerate(calls) if " up -d --wait " in call
        )
    else:
        assert not any(" stop " in call for call in calls)
    assert any(call.startswith("image inspect ") and call.endswith(backup_image) for call in calls)
    stopped = subprocess.run(
        [
            "make",
            f"down-{environment}-backup",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={tmp_path / 'missing.env'}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert stopped.returncode == 0, stopped.stderr
    service_config, stop = log.read_text().splitlines()[len(calls) :]
    assert service_config.endswith(" config --no-interpolate --services")
    assert str(tmp_path / "missing.env") not in service_config
    assert stop == f"compose --project-name tenant-{environment} stop backup"


def test_resolved_compose_contract_shares_project_scoped_monitor_status() -> None:
    output = _make(
        "SCAFFOLD_PROFILE=server-rendered-django",
        "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
        "verify-backup-compose",
    ).stdout

    assert "config --format json" in output
    assert "docker run --rm -i --entrypoint jq" in output
    assert ".services.backup.volumes" in output
    assert ".services.monitor.volumes" in output
    assert "BACKUP_STATUS_DIR" in output
    assert '$project + "_backup_status"' in output


def test_restore_dispatches_to_shared_workflow() -> None:
    output = _make(
        "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
        "restore-prod",
        "CONFIRM=restore-prod",
        "BACKUP_SNAPSHOT=abcdef01",
    ).stdout

    assert "scripts/restore.py" in output
    assert '--snapshot "abcdef01" --confirm "restore-prod" prod' in output


def test_backup_configuration_boundaries_remain_project_owned() -> None:
    compose = (_repository_root() / "profiles/immutable-backup/compose.yml").read_text()

    for variable in (
        "BACKUP_DATABASE_HOST",
        "BACKUP_FILENAME",
        "BACKUP_HOST",
        "BACKUP_KEEP_DAILY",
        "BACKUP_KEEP_MONTHLY",
        "BACKUP_KEEP_WEEKLY",
        "BACKUP_LOCAL_PATH",
        "BACKUP_PASSWORD",
        "BACKUP_REPOSITORY",
        "BACKUP_RUNTIME_GID",
        "BACKUP_RUNTIME_UID",
        "BACKUP_STATUS_DIR",
        "BACKUP_TAG",
        "POSTGRES_DB",
        "POSTGRES_PASSWORD",
        "POSTGRES_USER",
    ):
        assert "${" + variable in compose


def test_routine_teardown_preserves_all_persistent_volume_classes() -> None:
    react_down = _make(
        "SCAFFOLD_PROFILE=react-vite",
        "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
        "down-prod",
    ).stdout
    server_down = _make(
        "SCAFFOLD_PROFILE=server-rendered-django",
        "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
        "down-dev",
    ).stdout
    react_compose = (_repository_root() / "deploy/docker-compose.prod.yml").read_text()
    server_compose = (
        _repository_root() / "profiles/server-rendered-django/release.compose.yml"
    ).read_text()
    backup_compose = (_repository_root() / "profiles/immutable-backup/compose.yml").read_text()

    assert "down -v" not in react_down
    assert "down -v" not in server_down
    assert "pgdata:" in react_compose
    assert "postgres_data:" in server_compose
    assert "staticfiles:" in react_compose
    assert "media:" in server_compose
    assert "backup_status:" in backup_compose
    assert "backup_working:" in backup_compose


def test_non_root_storage_is_prepared_without_initializing_restic() -> None:
    compose = (_repository_root() / "profiles/immutable-backup/compose.yml").read_text()
    initialization = compose.split("  backup-init:", 1)[1].split("  backup:", 1)[0]
    snapshots = _make("SCAFFOLD_BACKUP_PROFILE=immutable-backup", "snapshots-prod").stdout

    assert 'user: "0:0"' in initialization
    assert "install -d" in initialization
    assert "restic init" not in initialization
    assert "scripts/snapshots.py" in snapshots
    assert "backup-init" not in snapshots


def test_make_exercises_real_backup_and_isolated_restore_entrypoints() -> None:
    exercise = _make("SCAFFOLD_BACKUP_PROFILE=immutable-backup", "exercise-backup-profile").stdout

    assert ".tmp/immutable-backup-exercise" in exercise
    assert "exercise.compose.yml" in exercise
    assert exercise.index("backup once") < exercise.index("backup verify")
    assert exercise.index("backup verify") < exercise.index("backup snapshots")
    assert "/backup-status/last-backup" in exercise
    assert "/backup-status/last-restore-verification" in exercise
    assert "backup_restore_verify_%" in exercise
    assert "down -v --remove-orphans" in exercise


def test_worker_uses_bounded_retry_interval_after_failure() -> None:
    worker = _operation("watch()", 'case "${1:-watch}"')
    success = worker.split("if backup_once scheduled && verify_restore; then", 1)[1].split(
        "else", 1
    )[0]
    failure = worker.split("else", 1)[1].split("\n      fi", 1)[0]

    assert "BACKUP_RETRY_INTERVAL_SECONDS:-${inspection_interval}" in worker
    assert 'retry_interval="${backup_interval}"' in worker
    assert "now + backup_interval" in success
    assert "now + retry_interval" in failure
    assert 'sleep "${inspection_interval}"' in worker
