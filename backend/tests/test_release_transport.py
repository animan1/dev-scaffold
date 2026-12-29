from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from compose_test_settings import compose_test_settings

ROOT = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize(
    "failure", ["", "confirmation", "dirty", "selection", "preflight", "restore"]
)
def test_recovery_uses_one_snapshot_and_stops_on_failure(
    environment: str, failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = tmp_path / "prepared.env"
    state = tmp_path / "state" / "tenant" / environment
    state.mkdir(mode=0o700, parents=True)
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\nDEPLOYMENT_STATE_PATH={state}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        "SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
    )
    commit = "a" * 40
    snapshot = "b" * 64
    log = tmp_path / "commands"
    git = tmp_path / "git"
    git.write_text(
        "#!/bin/sh\n"
        'echo "git $*" >> "$LOG"\n'
        'if [ "$1" = status ] && [ "$FAILURE" = dirty ]; then echo modified; fi\n'
    )
    git.chmod(0o755)
    make = tmp_path / "record-make"
    make.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$LOG"\n'
        'case "$1" in\n'
        '  snapshots-*) [ "$FAILURE" != selection ] || exit 1\n'
        f'    echo "export RELEASE_REVISION={commit}" > "${{3#ENV_FILE=}}"\n'
        f'    echo "export BACKUP_SNAPSHOT={snapshot}" >> "${{3#ENV_FILE=}}" ;;\n'
        '  .check-up-*) [ "$FAILURE" != preflight ] || exit 1 ;;\n'
        '  restore-*) [ "$FAILURE" != restore ] || exit 1 ;;\n'
        "esac\n"
    )
    make.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("LOG", str(log))
    monkeypatch.setenv("FAILURE", failure)
    target = f"recover-{environment}"
    monkeypatch.setenv("CONFIRM", target)
    result = subprocess.run(
        [
            "make",
            target,
            f"MAKE_COMMAND={make}",
            f"{environment.upper()}_ENV_FILE={private}",
            *([] if failure == "confirmation" else [f"CONFIRM={target}"]),
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    calls = log.read_text().splitlines() if log.exists() else []
    steps = [line.split()[0] for line in calls]
    early_failures = {
        "confirmation": [],
        "dirty": ["git"],
        "selection": ["git", f"snapshots-{environment}"],
    }
    if failure in early_failures:
        assert steps == early_failures[failure]
        return
    assert calls[1].startswith(f"snapshots-{environment} SELECT=newest ENV_FILE=")
    assert calls[4] == f"git switch --detach {commit}"
    expected = ["setup"] if environment == "dev" else ["download", "image-check"]
    expected.append(f".check-up-{environment}")
    if failure != "preflight":
        expected.append(f"restore-{environment}")
        restore = calls[steps.index(f"restore-{environment}")]
        assert f"BACKUP_SNAPSHOT={snapshot} CONFIRM=restore-{environment}" in restore
        assert f"RELEASE_REVISION={commit}" in restore
    if not failure:
        expected.extend([f"up-{environment}", f"verify-{environment}"])
    assert steps[5:] == expected
    markers = list((state / "deployments").glob("*.json"))
    if failure == "preflight":
        assert not markers
        return
    (marker,) = markers
    record = json.loads(marker.read_text())
    assert record["compose_project"] == f"tenant-{environment}"
    assert record["operation"] == "rollback"
    assert record["snapshot"] == snapshot and record["revision"] == commit
    assert record["outcome"] == ("pending" if failure == "restore" else "restored")


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize(
    "failure",
    ["", "snapshot", "download", "confirmation", "unknown", "explicit", "missing", "fallback"],
)
def test_rollback_validates_pair_before_database_restore(
    environment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    checkout_source = environment == "dev"
    if checkout_source and failure == "download":
        failure = "setup"
    commit = "a" * 40
    snapshot = "b" * 64
    image = "sha256:" + "c" * 64
    checkout = tmp_path / "checkout"
    releases = checkout / "deploy/releases"
    releases.mkdir(parents=True)
    (releases / f"{commit}.env").write_text(f"RELEASE_BACKEND_IMAGE={image}\n")
    state = tmp_path / "state"
    directory = state / "saved-tenant" / environment
    directory.mkdir(parents=True, mode=0o700)
    private = tmp_path / "runtime.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\nDEPLOYMENT_STATE_PATH={directory}\n"
        f"APPLICATION_SOURCE={'checkout' if checkout_source else 'release'}\n"
        "DEV_COMPOSE_PROFILES=--profile backup\n"
    )
    artifacts = "releases/" + "d" * 32
    retained = directory / artifacts
    retained.mkdir(parents=True)
    (retained / "release.env").write_text("SCAFFOLD_PROFILE=server-rendered-django\n")
    entries = directory / "deployments"
    entries.mkdir()
    (entries / "old.json").write_text(
        json.dumps(
            {
                "compose_project": f"tenant-{environment}",
                "previous": {
                    "revision": commit,
                    "images": {"backend": image},
                    "artifacts": artifacts,
                },
                "snapshot": snapshot,
            }
        )
    )
    git = tmp_path / "git"
    git.write_text(
        '#!/bin/sh\ncase "$1" in status) ;; rev-parse) echo /git ;; *) echo "$1" >> "$ROLLBACK_LOG" ;; esac\n'
    )
    make = tmp_path / "make"
    make.write_text(
        '#!/bin/sh\necho "$1" >> "$ROLLBACK_LOG"\n'
        'if [ "$ENVIRONMENT" != dev ] && [ "$1" != "verify-$ENVIRONMENT" ]; then\n'
        'case " $* " in *" SCAFFOLD_PROFILE=server-rendered-django "*) ;; *) exit 2 ;; esac\n'
        "fi\n"
        'case "$1:$FAILURE" in download:download|setup:setup) exit 1 ;; esac\n'
    )
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\necho snapshot-check >> "$ROLLBACK_LOG"\n'
        '[ "$COMPOSE_PROJECT_NAME" = tenant-"$ENVIRONMENT" ] || exit 2\n'
        'if [ "$ENVIRONMENT" != dev ]; then\n'
        'case " $* " in *" --env-file $RETAINED_MANIFEST "*) ;; *) exit 2 ;; esac\n'
        'case " $* " in *" -f profiles/server-rendered-django/release.compose.yml "*) ;; *) exit 2 ;; esac\n'
        "fi\n"
        'case " $* " in *" run --rm --no-deps --pull never --entrypoint sh "*) ;; *) exit 2 ;; esac\n'
        '[ "$FAILURE" != snapshot ] || exit 1\n'
        'echo "$INVENTORY"\n'
    )
    git.chmod(0o755)
    make.chmod(0o755)
    docker.chmod(0o755)
    log = tmp_path / "rollback.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("ROLLBACK_LOG", str(log))
    monkeypatch.setenv("RETAINED_MANIFEST", str(retained / "release.env"))
    records = [
        {
            "id": snapshot,
            "time": "2026-01-01T00:00:00Z",
            "tags": [f"release-revision:{commit}", "release-identity:" + "a" * 64],
        }
    ]
    if failure == "fallback":
        latest = json.loads((entries / "old.json").read_text())
        latest["snapshot"] = "e" * 64
        (entries / "recent.json").write_text(json.dumps(latest))
        records.append({"id": "e" * 64, "time": "2025-12-30T00:00:00Z", "tags": []})
        failure = ""
    if failure in ("unknown", "explicit", "missing"):
        records.append({"id": "f" * 64, "time": "2026-01-02T12:00:00+01:00", "tags": []})
        if failure == "missing":
            records.pop(0)
    monkeypatch.setenv("INVENTORY", json.dumps(records))
    monkeypatch.setenv("FAILURE", failure)
    monkeypatch.setenv("ENVIRONMENT", environment)
    confirm = "rollback-other" if failure == "confirmation" else f"rollback-{environment}"
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "scripts/rollback.py"),
            str(make),
            environment,
            "--common-env-file",
            str(ROOT / "deploy/.env.common"),
            "--env-file",
            str(private),
            "--confirm",
            confirm,
            *(["--revision", commit, "--snapshot", snapshot] if failure == "explicit" else []),
        ],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    if failure in ("unknown", "explicit"):
        assert "2026-01-01T00:00:00+00:00" in result.stdout
        assert "ago)" in result.stdout
        assert "f" * 64 in result.stdout
        assert "2026-01-02T11:00:00+00:00" in result.stdout
        if failure == "unknown":
            assert f"RELEASE_REVISION={commit} BACKUP_SNAPSHOT={snapshot}" in result.stderr
            assert f"make restore-{environment}" in result.stderr
        else:
            failure = ""
    assert (result.returncode == 0) == (not failure), result.stderr
    expected = {
        "confirmation": [],
        "unknown": ["snapshot-check"],
        "missing": ["snapshot-check"],
        "snapshot": ["snapshot-check"],
        "setup": ["snapshot-check", "switch", "setup"],
        "download": ["snapshot-check", "switch", "download"],
        "": [
            "snapshot-check",
            "switch",
            *(["setup"] if checkout_source else ["download", "image-check"]),
            f".check-up-{environment}",
            "snapshot-check",
            f"restore-{environment}",
            f"up-{environment}",
            f"verify-{environment}",
        ],
    }
    assert (log.read_text().splitlines() if log.exists() else []) == expected[failure]


def test_download_rejects_a_revision_other_than_head(tmp_path: Path) -> None:
    previous = subprocess.check_output(["git", "rev-parse", "HEAD^"], cwd=ROOT, text=True).strip()
    manifest = tmp_path / "previous.env"
    result = subprocess.run(
        ["make", "download", f"RELEASE_REVISION={previous}", f"RELEASE_FILE={manifest}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "release revision does not match HEAD" in result.stderr
    assert not manifest.exists()


@pytest.mark.parametrize("scenario", ["dirty", "success", "unavailable"])
def test_download_latest_delegates_the_selected_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    commit = "a" * 40
    git = tmp_path / "git"
    git.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  status) if [ "$SCENARIO" = dirty ]; then echo " M Makefile"; fi ;;\n'
        "  cat-file) exit 0 ;;\n"
        f"  rev-parse) echo {'b' * 40} ;;\n"
        '  switch) echo "$*" >> "$LATEST_LOG" ;;\n'
        "  *) exit 1 ;;\nesac\n"
    )
    gh = tmp_path / "gh"
    run = {
        "id": 42,
        "head_sha": commit,
        "head_branch": "main",
        "event": "push",
        "status": "completed",
        "conclusion": "success",
    }
    gh.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  repo) echo owner/tenant ;;\n"
        '  api) echo "$*" >> "$LATEST_LOG"; '
        f"echo '{json.dumps({'workflow_runs': [run]})}' ;;\n"
        "  *) exit 1 ;;\nesac\n"
    )
    make = tmp_path / "download-command"
    make.write_text(
        "#!/bin/sh\n"
        'echo "$* $SCAFFOLD_DOWNLOAD_RUN_ID" >> "$LATEST_LOG"\n'
        '[ "$SCENARIO" != unavailable ] || { echo "artifact unavailable" >&2; exit 1; }\n'
    )
    for command in (git, gh, make):
        command.chmod(0o755)
    log = tmp_path / "latest.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("LATEST_LOG", str(log))
    monkeypatch.setenv("SCENARIO", scenario)
    result = subprocess.run(
        ["make", "download-latest", f"MAKE_COMMAND={make}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (scenario == "success"), result.stderr
    if scenario == "dirty":
        assert not log.exists()
        assert "Commit changes" in result.stderr
    else:
        assert log.read_text().splitlines() == [
            "api repos/owner/tenant/actions/workflows/ci.yml/runs?branch=main&event=push&status=success&per_page=1",
            f"switch --detach {commit}",
            "download 42",
        ]


def write_retained_archive(
    path: Path, config: bytes, image: str, descriptor: bytes, digest: str
) -> None:
    config_path = "blobs/sha256/" + image.split(":")[1]
    members = {
        config_path: config,
        "blobs/sha256/" + digest.split(":")[1]: descriptor,
        "manifest.json": json.dumps([{"Config": config_path, "Layers": []}]).encode(),
        "index.json": json.dumps({"manifests": [{"digest": digest}]}).encode(),
    }
    with tarfile.open(path, "w") as archive:
        for name, contents in members.items():
            item = tarfile.TarInfo(name)
            item.size = len(contents)
            archive.addfile(item, io.BytesIO(contents))


@pytest.mark.parametrize(
    "source", ["cached", "retained", "archived", "published", "wrong-platform"]
)
def test_download_prepares_the_exact_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    artifact = tmp_path / "artifact"
    artifact.mkdir()
    dest = tmp_path / "destination"
    dest.mkdir()
    prefix = "ghcr.io/owner/tenant"
    config = json.dumps(
        {"os": "linux", "architecture": "amd64", "rootfs": {"diff_ids": []}}
    ).encode()
    image = "sha256:" + hashlib.sha256(config).hexdigest()
    descriptor = json.dumps({"config": {"digest": image}, "layers": []}).encode()
    digest = "sha256:" + hashlib.sha256(descriptor).hexdigest()
    manifest = (dest if source == "cached" else artifact) / f"{commit}.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={commit}\nRELEASE_IMAGE_PREFIX={prefix}\n"
        f"RELEASE_BACKEND_IMAGE={prefix}-backend@{digest}\n"
        f"RELEASE_WEB_IMAGE={prefix}-web@{digest}\n"
    )
    records: dict[str, dict[str, object]] = {
        "source-check": {"schema": 1, "source": "source-checks"},
        "image-check": {
            "schema": 1,
            "platform": "linux/arm64" if source == "wrong-platform" else "linux/amd64",
            "image_ids": {"backend": image, "web": image},
        },
        "integration-check": {"image_ids": {"backend": image, "web": image}},
        "runtime-check": {"image_ids": {"backend": image, "web": image}},
    }
    for check, evidence in records.items():
        manifest.with_name(f"{commit}-{check}.json").write_text(
            json.dumps(dict(evidence, revision=commit, profile="react-vite"))
        )
    state = tmp_path / "state"
    directory = state / "saved-tenant/prod"
    private = tmp_path / "runtime.env"
    private.write_text(
        "SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=none\n"
        f"COMPOSE_PROJECT_NAME=tenant-prod\nDEPLOYMENT_STATE_PATH={directory}\n"
    )
    if source in ("retained", "archived"):
        directory.mkdir(parents=True, mode=0o700)
        retained_path = "releases/" + "a" * 32
        retained = directory / retained_path
        retained.mkdir(parents=True)
        shutil.copyfile(manifest, retained / "release.env")
        (retained / "image-ids.json").write_text(json.dumps({"backend": image, "web": image}))
        (retained / "runtime-images.json").write_text("{}")
        write_retained_archive(retained / "images.tar", config, image, descriptor, digest)
        for check in records:
            shutil.copyfile(
                manifest.with_name(f"{commit}-{check}.json"), retained / f"{check}.json"
            )
        entries = directory / "deployments"
        entries.mkdir()
        (entries / "attempt.json").write_text(
            json.dumps(
                {
                    "compose_project": "tenant-prod",
                    "previous": {"revision": commit, "artifacts": retained_path},
                }
            )
        )
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$GH_LOG"\n'
        'case "$*" in\n'
        '  "repo view "*) echo owner/tenant ;;\n'
        '  "api "*"/workflows/"*) '
        f"""echo '{{"workflow_runs":[{{"id":1,"head_sha":"{commit}","head_branch":"main","event":"push","status":"completed","conclusion":"success"}}]}}' ;;\n"""
        '  "api "*"/artifacts"*) '
        f"""echo '{{"artifacts":[{{"name":"release-{commit}","expired":false}}]}}' ;;\n"""
        '  "run download "*) for directory do :; done; mkdir -p "$directory"; '
        'cp "$ARTIFACT"/* "$directory" ;;\n'
        "  *) exit 1 ;;\nesac\n"
    )
    gh.chmod(0o755)
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        "  version*) echo linux/amd64 ;;\n"
        f'  "image inspect --format "*"{{{{.Id}}}}"*) echo "linux/amd64 {image}" ;;\n'
        '  "image inspect --format "*) echo linux/amd64 ;;\n'
        '  "pull --platform linux/amd64 ghcr.io/"*"@sha256:"*) ;;\n'
        '  "image load --input "*) tar -xOf "$4" index.json | grep -q "ghcr.io/owner/tenant-backend@sha256:" ;;\n'
        '  "image inspect "*) [ "$DOWNLOAD_TEST_SOURCE" = cached ] || '
        'grep -q "^image load --input " "$DOCKER_LOG" || '
        'grep -Fqx "pull --platform linux/amd64 $3" "$DOCKER_LOG" || exit 1; '
        f"""echo '[{{"Id":"{image}","Os":"linux","Architecture":"amd64","Config":{{"Labels":{{"org.opencontainers.image.revision":"{commit}"}}}}}}]' ;;\n"""
        "  *) exit 1 ;;\nesac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "gh.log"
    monkeypatch.setenv("ARTIFACT", str(artifact))
    monkeypatch.setenv("GH_LOG", str(log))
    local = source in ("cached", "retained", "archived")
    monkeypatch.setenv("DOWNLOAD_TEST_SOURCE", "cached" if source == "retained" else source)
    docker_log = tmp_path / "docker.log"
    monkeypatch.setenv("DOCKER_LOG", str(docker_log))
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    selected = dest / f"{commit}.env"
    result = subprocess.run(
        [
            "make",
            "download",
            "SCAFFOLD_PROFILE=react-vite",
            "SCAFFOLD_BACKUP_PROFILE=none",
            f"PROD_ENV_FILE={private}",
            f"RELEASE_FILE={selected}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (source != "wrong-platform"), result.stderr
    assert selected.is_file() == (source != "wrong-platform")
    assert log.exists() == (not local)
    if log.exists():
        assert f"head_sha={commit}" in log.read_text()
    pulls = [line for line in docker_log.read_text().splitlines() if line.startswith("pull ")]
    assert len(pulls) == (2 if source == "published" else 0)
    assert ("image load --input " in docker_log.read_text()) == (source == "archived")


@pytest.mark.parametrize("compose_succeeds", [True, False])
@pytest.mark.parametrize(
    ("environment", "volumes", "confirm"),
    [
        ("dev", False, "containers"),
        ("dev", True, "containers volumes"),
        ("dev", False, "containers release-records"),
        ("prod", False, "containers"),
        ("prod", True, "volumes containers"),
        ("prod", False, "containers release-records"),
        ("prod", True, "containers volumes deployment-state release-records"),
        ("ephemeral", True, "containers volumes deployment-state"),
    ],
)
def test_remove_environment_clears_only_owned_release_state(
    tmp_path: Path,
    compose_succeeds: bool,
    environment: str,
    volumes: bool,
    confirm: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
    (checkout / ".gitignore").write_text(".local/\n/deploy/releases/*\n")
    revision = "a" * 40
    state = tmp_path / "state"
    evidence = (
        checkout / ".local/checks/react-vite" / f"{revision}.json",
        checkout / "deploy/releases" / f"{revision}.env",
        checkout / "deploy/releases" / f"{revision}-source-check.json",
        checkout / "deploy/releases" / f"{revision}.runtime-check.json",
    )
    directory = state / "tenant" / environment
    removed = (directory / "deployments/attempt.json", directory / "releases/retained/images.tar")
    kept = (
        checkout / "deploy/.env.prod",
        checkout / "deploy/releases/operator-notes.txt",
        checkout / "backups/snapshot",
        state / "other/prod/deployments/attempt.json",
    )
    caches = (checkout / "frontend/node_modules/cache", checkout / "frontend/coverage/report")
    for path in (*evidence, *removed, *kept, *caches):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    directory.chmod(0o700)
    common = tmp_path / "common.env"
    common.write_text("SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n")
    env_files = {name: tmp_path / f"{name}.env" for name in ("dev", "prod", "ephemeral")}
    env_files[environment].write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\nDEPLOYMENT_STATE_PATH={directory}\n"
    )
    docker = tmp_path / "docker"
    docker.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*"\nexit {0 if compose_succeeds else 1}\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "unrelated-project")
    result = subprocess.run(
        [
            "make",
            "-f",
            str(ROOT / "Makefile"),
            f"rm-{environment}",
            f"COMMON_ENV_FILE={common}",
            *(f"{name.upper()}_ENV_FILE={path}" for name, path in env_files.items()),
            f"CONFIRM={confirm}",
        ],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == compose_succeeds, result.stderr
    down = "down -v --remove-orphans" if volumes else "down --remove-orphans"
    assert f"compose --project-name tenant-{environment} {down}" in result.stdout
    release_records = "release-records" in confirm.split()
    assert all(
        path.exists() == ("deployment-state" not in confirm.split() or not compose_succeeds)
        for path in removed
    )
    assert all(path.exists() == (not release_records or not compose_succeeds) for path in evidence)
    assert all(path.exists() for path in kept)
    assert all(path.exists() for path in caches)


def test_rm_prod_requires_confirmation_and_uses_production_compose(tmp_path: Path) -> None:
    rejected = subprocess.run(
        ["make", "rm-prod", "CONFIRM="], cwd=ROOT, capture_output=True, text=True
    )
    assert rejected.returncode != 0
    assert "make rm-prod CONFIRM=" in rejected.stderr
    output = dry_run(
        "react-vite",
        "rm-prod",
        "CONFIRM=volumes containers",
        "PROJECT_NAME=tenant",
        f"PROD_ENV_FILE={tmp_path / 'prod.env'}",
        "RELEASE_FILE=/nonexistent/release.env",
    )
    assert "scripts/rm.py" in output
    assert f'--env-file "{tmp_path / "prod.env"}"' in output
    assert '--confirm "volumes containers" prod' in output
    assert "/nonexistent/release.env" not in output


def test_rm_ephemeral_checks_the_prepared_project_despite_legacy_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    development = tmp_path / "dev.env"
    ephemeral = tmp_path / "ephemeral.env"
    for private in (development, ephemeral):
        private.write_text("COMPOSE_PROJECT_NAME=protected-dev\n")
    marker = tmp_path / "docker-ran"
    docker = tmp_path / "docker"
    docker.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    result = subprocess.run(
        [
            "make",
            "rm-ephemeral",
            "CONFIRM=containers volumes deployment-state",
            f"DEV_ENV_FILE={development}",
            f"EPHEMERAL_ENV_FILE={ephemeral}",
            "EPHEMERAL_COMPOSE_PROJECT=unrelated",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "must be distinct" in result.stderr
    assert not marker.exists()


def test_build_prepares_each_missing_pinned_runtime_dependency_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    postgres = "postgres:16@sha256:" + "a" * 64
    nginx = "nginx:1.27@sha256:" + "b" * 64
    compose = tmp_path / "release.yml"
    compose.write_text(
        f"services:\n  db:\n    image: {postgres}\n"
        f"  ingress:\n    image: {nginx}\n"
        '  app:\n    image: "${RELEASE_BACKEND_IMAGE}"\n'
    )
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  "image inspect "*postgres*) exit 1 ;;\n'
        '  "image inspect "*nginx*) echo linux/arm64 ;;\n'
        '  "pull "*) printf "%s\\n" "$*" >> "$DOCKER_LOG" ;;\n'
        "  *) exit 99 ;;\n"
        "esac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    subprocess.run(
        [
            "python3",
            str(ROOT / "scripts/pull_runtime_images.py"),
            str(tmp_path),
            "--platform",
            "linux/arm64",
            compose.name,
            compose.name,
        ],
        check=True,
    )
    assert log.read_text().splitlines() == [f"pull --platform linux/arm64 {postgres}"]


def prepared_prod_config(services: dict[str, dict[str, object]], revision: str) -> str:
    database = {"POSTGRES_USER": "app", "POSTGRES_PASSWORD": "fake", "POSTGRES_DB": "app"}
    services["db"]["environment"] = database
    services["backend"]["environment"] = {
        "RELEASE_REVISION": revision,
        "DJANGO_SECRET_KEY": "test-key",
        "DJANGO_ALLOWED_HOSTS": "127.0.0.1",
        "DATABASE_URL": "postgresql://app:fake@db:5432/app",
    }
    services["nginx"]["ports"] = [{"host_ip": "127.0.0.1", "published": "18080"}]
    if "backup" in services:
        services["backup"]["user"] = "10001:20"
        services["backup"]["environment"] = {
            **database,
            "RESTIC_REPOSITORY": "/backups",
            "RESTIC_PASSWORD": "fake",
        }
    return json.dumps({"services": services})


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize("prior_success", [False, True])
def test_first_startup_retry_without_a_running_application(
    tmp_path: Path, environment: str, prior_success: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = f"tenant-{environment}"
    state = tmp_path / "state" / "tenant" / environment
    state.mkdir(mode=0o700, parents=True)
    private = tmp_path / "private.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME={project}\nDEPLOYMENT_STATE_PATH={state}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        "SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
        "DEV_COMPOSE_PROFILES=--profile backup\nDATABASE_URL=postgresql://app:fake@db:5432/app\n"
        "HOST_INGRESS=1\nREQUIRE_RELEASE_VALIDATION=0\n"
    )
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "c" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"RELEASE_REVISION={commit}\nSCAFFOLD_PROFILE=react-vite\n"
        + "".join(f"RELEASE_{role}_IMAGE={image}\n" for role in ("BACKEND", "WEB", "BACKUP"))
    )
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") echo "$COMPOSE_JSON" ;;\n'
        '  *"config --images") echo "$IMAGE" ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        '  image*) echo "linux/arm64 $IMAGE" ;;\n'
        '  *"backup scaffold-backup once") printf "BACKUP_SNAPSHOT_REVISION=unknown\\nBACKUP_SNAPSHOT_ID=%064d\\n" 1 ;;\n'
        '  *"app.manage migrate") [ "$FAIL" = 0 ] || exit 1 ;;\n'
        '  *"up -d --no-build --pull never") touch "$RUNNING" ;;\n'
        '  *"ps -q backend") [ ! -f "$RUNNING" ] || echo backend-container ;;\n'
        '  *"{{.Image}}"*) echo "$IMAGE" ;;\n'
        f'  *"{{{{json .Config.Env}}}}"*) echo \'["RELEASE_REVISION={commit}"]\' ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("LOG", str(tmp_path / "calls"))
    monkeypatch.setenv("IMAGE", image)
    monkeypatch.setenv("RUNNING", str(tmp_path / "running"))
    services = ("backend", "nginx", "db", "backup", "backup-init")
    monkeypatch.setenv(
        "COMPOSE_JSON", prepared_prod_config({name: {"image": image} for name in services}, commit)
    )
    command = [
        "make",
        f"up-{environment}",
        f"{environment.upper()}_ENV_FILE={private}",
        f"RELEASE_FILE={manifest}",
    ]
    entries = state / "deployments"
    monkeypatch.setenv("FAIL", "1")
    first = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert first.returncode != 0
    assert "app.manage migrate" in (tmp_path / "calls").read_text()
    if prior_success:
        (attempt,) = entries.glob("*.json")
        failed = json.loads(attempt.read_text())
        (entries / "0.json").write_text(json.dumps({**failed, "outcome": "succeeded"}))
    retry = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert retry.returncode != 0
    monkeypatch.setenv("FAIL", "0")
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text()
    assert calls.count("app.manage migrate") == 3
    assert calls.count("backup scaffold-backup once") == 3
    assert calls.index("backup scaffold-backup once") < calls.index("app.manage migrate")
    assert "BACKUP_ROLLBACK_TAG=" not in calls
    assert "backup scaffold-backup record-release" in calls
    records = sorted(entries.glob("[1-9]*.json"))
    assert all(json.loads(path.read_text())["snapshot_revision"] == "unknown" for path in records)
    assert [json.loads(path.read_text())["outcome"] for path in records] == [
        "failed",
        "failed",
        "succeeded",
    ]


@pytest.mark.parametrize("mode", ["resume", "backup-fails"])
def test_uncertain_deployment_takes_backup_before_retry(
    tmp_path: Path, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "tenant" / "prod"
    state.mkdir(parents=True, mode=0o700)
    entries = state / "deployments"
    entries.mkdir()
    previous = "a" * 40
    (entries / "previous.json").write_text(
        json.dumps({"revision": previous, "compose_project": "tenant-prod", "outcome": "failed"})
    )
    manifest = tmp_path / "release.env"
    target = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "c" * 64
    manifest.write_text(
        f"RELEASE_REVISION={target}\nSCAFFOLD_PROFILE=react-vite\n"
        + "".join(
            f"RELEASE_{role}_IMAGE=sha256:{'c' * 64}\n" for role in ("BACKEND", "WEB", "BACKUP")
        )
    )
    private = tmp_path / "prod.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-prod\nAPPLICATION_SOURCE=release\nDEPLOYMENT_STATE_PATH={state}\n"
        "SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
        "HOST_INGRESS=1\nREQUIRE_RELEASE_VALIDATION=1\n"
    )
    backed_up = tmp_path / "backed-up"
    deployed = tmp_path / "deployed"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"ps -q backend") echo backend-container ;;\n'
        f'  *"{{{{.Image}}}}"*) echo {image} ;;\n'
        f'  *"{{{{json .Config.Env}}}}"*) echo \'["RELEASE_REVISION={target}"]\' ;;\n'
        '  *"backup scaffold-backup once")\n'
        f"    [ '{mode}' != backup-fails ] || exit 1\n"
        f"    touch '{backed_up}'\n"
        '    printf "BACKUP_SNAPSHOT_REVISION=unknown\\nBACKUP_SNAPSHOT_ID=%064d\\n" 1 ;;\n'
        f'  *"app.manage migrate") test -f "{backed_up}" && touch "{deployed}" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv(
        "COMPOSE_JSON",
        prepared_prod_config(
            {
                name: {"image": image}
                for name in ("backend", "nginx", "db", "backup", "backup-init")
            },
            target,
        ),
    )
    monkeypatch.setenv("DOCKER_DEFAULT_PLATFORM", "linux/arm64")
    write_promotion_evidence(
        manifest, target, {role: image for role in ("backend", "web", "backup")}, ""
    )
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "scripts/up.py"),
            "--manifest",
            str(manifest),
            "--common-env-file",
            str(ROOT / "deploy/.env.common"),
            "--env-file",
            str(private),
        ],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (mode == "resume"), result.stderr
    assert deployed.exists() == (mode == "resume")
    (record,) = entries.glob("[0-9]*.json")
    logged = json.loads(record.read_text())
    assert logged["revision"] == target
    assert logged["resumed_after"] == previous
    assert logged.get("snapshot") == (f"{1:064d}" if mode == "resume" else None)
    assert logged["deployment_started"] == (mode == "resume")
    assert "make history-<env>" in result.stdout


def test_up_prod_recommends_build_before_calling_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\necho 'unexpected Docker call' >&2\nexit 1\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    manifest = tmp_path / "missing.env"
    private = tmp_path / "prod.env"
    private.write_text("COMPOSE_PROJECT_NAME=tenant-prod\nAPPLICATION_SOURCE=release\n")
    result = subprocess.run(
        ["make", "up-prod", f"PROD_ENV_FILE={private}", f"RELEASE_FILE={manifest}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert f"Missing release manifest {manifest}" in result.stderr
    assert "Run make build" in result.stderr
    assert "unexpected Docker call" not in result.stderr


@pytest.mark.parametrize("failure", ["", "image", "project"])
def test_runtime_evidence_matches_the_running_release(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    backend = "sha256:" + "a" * 64
    web = "sha256:" + "b" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={revision}\n"
        f"RELEASE_BACKEND_IMAGE={backend}\nRELEASE_WEB_IMAGE={web}\n"
    )
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  container) printf "%s\\n" "$CONTAINERS" ;;\n'
        '  image) for ref do :; done; printf "%s\\n" "$ref" ;;\n'
        "  *) exit 99 ;;\n"
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    running_backend = web if failure == "image" else backend
    project = "tenant-prod" if failure == "project" else "tenant-ephemeral"
    monkeypatch.setenv("CONTAINERS", f"{project} backend {running_backend}\n{project} nginx {web}")
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "scripts/record_runtime_check.py"),
            str(manifest),
            "react-vite",
            "tenant-ephemeral",
            "0",
            "backend",
            "nginx",
            "runtime-check",
            "backend-container\nweb-container",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    evidence = manifest.with_suffix(".runtime-check.json")
    assert (result.returncode == 0) == (not failure), result.stderr
    if failure:
        assert not evidence.exists()
    else:
        record = json.loads(evidence.read_text())
        assert record["revision"] == revision
        assert record["image_ids"] == {"backend": backend, "web": web}
        assert record["host_ingress"] is False


@pytest.mark.parametrize("failure", ["", "mutable", "revision", "platform", "user", "tool"])
def test_image_check_uses_only_recorded_local_images(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image_id = "sha256:" + "a" * 64
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$1" in\n'
        "  version) echo linux/arm64 ;;\n"
        '  image) printf "%s\\n" "$IMAGE_INSPECT" ;;\n'
        '  run) [ "$FAILURE" != tool ] && echo "example tool version" >&2 ;;\n'
        "  *) exit 99 ;;\n"
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("FAILURE", failure)
    monkeypatch.setenv(
        "IMAGE_INSPECT",
        json.dumps(
            [
                {
                    "Id": image_id,
                    "Os": "linux",
                    "Architecture": "amd64" if failure == "platform" else "arm64",
                    "Config": {
                        "User": "root" if failure == "user" else "app",
                        "Labels": {
                            "org.opencontainers.image.revision": "0" * 40
                            if failure == "revision"
                            else revision,
                        },
                    },
                }
            ]
        ),
    )
    manifest = tmp_path / "release.env"
    backend = "local/app:latest" if failure == "mutable" else image_id
    original = (
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={revision}\n"
        f"RELEASE_BACKEND_IMAGE={backend}\nRELEASE_WEB_IMAGE=local/web@{image_id}\n"
    )
    manifest.write_text(original)
    evidence = manifest.with_suffix(".image-check.json")
    command = [
        "make",
        "image-check",
        "SCAFFOLD_PROFILE=react-vite",
        "SCAFFOLD_BACKUP_PROFILE=none",
        "RELEASE_PLATFORM=",
        "RELEASE_BACKEND_USER=app",
        f"RELEASE_FILE={manifest}",
    ]
    result = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode != 0) == bool(failure), result.stderr
    assert manifest.read_text() == original
    if failure:
        assert not evidence.exists()
    else:
        entry = json.loads(evidence.read_text())
        assert entry["revision"] == revision
        assert entry["profile"] == "react-vite"
        assert entry["platform"] == "linux/arm64"
        assert entry["image_ids"] == {"backend": image_id, "web": image_id}
        assert entry["versions"] == dict.fromkeys(
            ("python", "gunicorn", "nginx"), "example tool version"
        )
    calls = log.read_text().splitlines() if log.exists() else []
    runs = [call for call in calls if call.startswith("run ")]
    if failure in ("", "tool"):
        assert runs[0] == (
            f"run --rm --pull=never --network=none --platform linux/arm64 "
            f"--entrypoint python {image_id} --version"
        )
        assert len(runs) == (1 if failure else 3)
    else:
        assert not runs
    assert all(call.split()[0] in ("version", "image", "run") for call in calls)
    if not failure:
        original_evidence = evidence.read_bytes()
        log.write_text("")
        repeated = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)
        assert "Reused image validation" in repeated.stdout
        assert all(not call.startswith("run ") for call in log.read_text().splitlines())
        mismatched = subprocess.run(
            [*command, "RELEASE_PLATFORM=linux/amd64"], cwd=ROOT, capture_output=True, text=True
        )
        assert mismatched.returncode != 0
        assert evidence.read_bytes() == original_evidence
        different_id = "sha256:" + "b" * 64
        manifest.write_text(original.replace(image_id, different_id))
        monkeypatch.setenv(
            "IMAGE_INSPECT", os.environ["IMAGE_INSPECT"].replace(image_id, different_id)
        )
        subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)
        assert json.loads(evidence.read_text())["image_ids"]["backend"] == different_id


def dry_run(profile: str, target: str, *options: str) -> str:
    with compose_test_settings(ROOT, f"SCAFFOLD_PROFILE={profile}", *options) as configured:
        return subprocess.run(
            ["make", "--no-print-directory", "--dry-run", target, *configured],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_release_build_targets_platform_and_labels_exact_revision(
    profile: str, tmp_path: Path
) -> None:
    revision = "a" * 40
    output = dry_run(
        profile,
        "build",
        "RELEASE_PLATFORM=linux/arm64",
        f"RELEASE_REVISION={revision}",
        "SCAFFOLD_BACKUP_PROFILE=none",
    )
    build_commands = output.split("python3 scripts/record_local_release.py", 1)[0]
    assert build_commands.count("--platform linux/arm64") == 2
    runtime_preparation = build_commands.split("python3 scripts/pull_runtime_images.py", 1)[1]
    assert '--platform "linux/arm64"' in runtime_preparation
    assert "$runtime_files" in runtime_preparation
    config = tmp_path / "release.env"
    config.write_text(f"SCAFFOLD_PROFILE={profile}\nSCAFFOLD_BACKUP_PROFILE=none\nHOST_INGRESS=0\n")
    runtime_files = subprocess.check_output(
        [
            sys.executable,
            str(ROOT / "scripts/compose_files.py"),
            "--common-env-file",
            str(ROOT / "deploy/.env.common"),
            "--env-file",
            str(config),
        ],
        text=True,
    ).split()
    if profile == "server-rendered-django":
        assert "profiles/server-rendered-django/release.compose.yml" in runtime_files
        assert "profiles/server-rendered-django/standalone.compose.yml" in runtime_files
    else:
        assert "deploy/docker-compose.prod.yml" in runtime_files
        assert "deploy/docker-compose.release.yml" in runtime_files
    assert f"test \"$head\" = '{revision}'" in output
    assert output.count('--label org.opencontainers.image.revision="$head"') == 2


@pytest.mark.parametrize(
    ("target", "options", "calls"),
    [
        ("help", (), 0),
        ("up-prod", (), 0),
        ("up-prod-db", (), 0),
        ("up-prod-backup", (), 0),
        ("up-ephemeral", (), 0),
    ],
)
def test_compose_resolution_only_runs_once_per_recipe(
    target: str, options: tuple[str, ...], calls: int, tmp_path: Path
) -> None:
    log = tmp_path / "resolver.log"
    resolver = tmp_path / "resolver.sh"
    resolver.write_text('echo resolve >> "$1"\necho deploy/docker-compose.prod.yml\n')
    dry_run("react-vite", target, f'COMPOSE_FILE_RESOLVER=bash "{resolver}" "{log}"', *options)
    assert (len(log.read_text().splitlines()) if log.exists() else 0) == calls


@pytest.mark.parametrize("change", ["clean", "tracked", "staged", "untracked", "wrong-revision"])
def test_build_checks_revision_and_uses_committed_context(
    change: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    files = (
        "Makefile",
        "deploy/.env.common",
        "deploy/.env.ephemeral.example",
        ".gitignore",
        "backend/Dockerfile",
        "profiles/react-vite/profile.mk",
        "profiles/release-transport.mk",
        "scripts/compose_files.py",
        "scripts/lifecycle_config.py",
        "scripts/profile_metadata.py",
        "scripts/release_bundle.py",
    )
    for name in files:
        target = checkout / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
    subprocess.run(["git", "add", "--", *files], cwd=checkout, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "-qm",
            "fixture",
        ],
        cwd=checkout,
        check=True,
    )
    (checkout / "backend/.env.private").write_text("ignored\n")
    if change in {"tracked", "staged"}:
        (checkout / "backend/Dockerfile").write_text("modified\n")
    if change == "staged":
        subprocess.run(["git", "add", "--", "backend/Dockerfile"], cwd=checkout, check=True)
    if change == "untracked":
        (checkout / "backend/untracked.txt").write_text("untracked\n")

    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        "for context; do :; done\n"
        'test -f "$context/Dockerfile" && test ! -e "$context/.env.private" || exit 1\n'
        'touch "$DOCKER_LOG"\n'
        "exit 23\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    command = ["make", "build", "SCAFFOLD_PROFILE=react-vite", "SCAFFOLD_BACKUP_PROFILE=none"]
    if change == "wrong-revision":
        command.append(f"RELEASE_REVISION={'0' * 40}")
    result = subprocess.run(command, cwd=checkout, capture_output=True, text=True)
    assert result.returncode != 0
    assert log.exists() == (change == "clean"), result.stderr
    if change == "clean":
        assert "Error 23" in result.stderr
    elif change == "wrong-revision":
        assert "RELEASE_REVISION must match HEAD" in result.stderr
    else:
        assert "Commit changes before building" in result.stderr


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_normal_release_keeps_native_build_behavior(profile: str) -> None:
    assert "--platform" not in dry_run(profile, "build", "RELEASE_PLATFORM=")


@pytest.mark.parametrize("environment", ["dev", "prod", "ephemeral"])
@pytest.mark.parametrize("backup_mode", ["disabled", "enabled", "fails"])
def test_standalone_migration_respects_backup_configuration(
    environment: str, backup_mode: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "a" * 64
    backup = backup_mode != "disabled"
    backup_profile = "immutable-backup" if backup or environment == "dev" else "none"
    state = tmp_path / "state"
    directory = state / "migration-test" / environment
    private = tmp_path / "runtime.env"
    private.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE={backup_profile}\n"
        f"HOST_INGRESS={'0' if environment == 'dev' else '1'}\n"
        f"DEV_COMPOSE_PROFILES={'--profile backup' if backup else ''}\n"
        "DATABASE_URL=postgresql://app:fake@db:5432/app\n"
        f"PROJECT_NAME=migration-test\nCOMPOSE_PROJECT_NAME=migration-test-{environment}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        f"DEPLOYMENT_STATE_DIR={state}\nDEPLOYMENT_STATE_PATH={directory}\n"
    )
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={revision}\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\n"
        + (f"RELEASE_BACKUP_IMAGE={image}\n" if backup else "")
    )
    directory.mkdir(parents=True, mode=0o700)
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"ps -q backend") echo backend-container ;;\n'
        f'  *"{{{{.Image}}}}"*) echo {image} ;;\n'
        f'  *"{{{{json .Config.Env}}}}"*) echo \'["RELEASE_REVISION={revision}"]\' ;;\n'
        '  *"backup scaffold-backup once") [ "$BACKUP_FAILS" = 0 ] || exit 23\n'
        '    for arg do case "$arg" in BACKUP_RELEASE_REVISION=*) echo "BACKUP_SNAPSHOT_REVISION=${arg#*=}" ;; esac; done\n'
        '    printf "BACKUP_SNAPSHOT_ID=%064d\\n" 1 ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("BACKUP_FAILS", str(int(backup_mode == "fails")))
    history_entries = []
    if environment == "dev" and backup_mode == "enabled":
        previous = {
            "compose_project": "migration-test-dev",
            "revision": "d" * 40,
            "outcome": "succeeded",
        }
        entries = directory / "deployments"
        entries.mkdir(parents=True)
        (entries / "0.json").write_text(json.dumps(previous))
        history_entries.append(previous)
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    monkeypatch.setenv(
        "COMPOSE_JSON",
        prepared_prod_config(
            {
                name: {"image": image}
                for name in (
                    "backend",
                    "nginx",
                    "db",
                    *(("backup", "backup-init") if backup else ()),
                )
            },
            revision,
        ),
    )
    result = subprocess.run(
        [
            "make",
            f"migrate-{environment}",
            *(
                f"{env.upper()}_ENV_FILE={private if env == environment else tmp_path / (env + '.env')}"
                for env in ("dev", "prod", "ephemeral")
            ),
            "SCAFFOLD_PROFILE=react-vite",
            f"SCAFFOLD_BACKUP_PROFILE={backup_profile}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode != 0) == (backup_mode == "fails"), result.stderr
    calls = log.read_text()
    assert ("backup scaffold-backup once" in calls) == backup
    assert "collectstatic" not in calls
    assert not any(line.endswith("up -d --no-build") for line in calls.splitlines())
    record = max((directory / "deployments").glob("*.json"))
    entry = json.loads(record.read_text())
    assert entry["operation"] == "migrate"
    if history_entries:
        assert entry["previous"] == {"revision": "d" * 40}
        assert f"BACKUP_RELEASE_REVISION={'d' * 40}" in calls
        assert f"BACKUP_ROLLBACK_TAG={entry['rollback_tag']}" in calls
    history = subprocess.check_output(
        [
            "make",
            "--no-print-directory",
            f"history-{environment}",
            f"{environment.upper()}_ENV_FILE={private}",
        ],
        cwd=ROOT,
        text=True,
    )
    assert json.loads(history) == [*history_entries, entry]
    if backup_mode == "fails":
        assert "app.manage migrate" not in calls
        assert entry["outcome"] == "failed"
    else:
        migration = "run --rm --no-deps --pull never backend python -m app.manage migrate"
        assert migration in calls
        if backup:
            assert calls.index("backup scaffold-backup once") < calls.index(migration)
            assert entry["snapshot"] == f"{1:064d}"
        else:
            assert "snapshot" not in entry
        assert entry["outcome"] == "succeeded"


@pytest.mark.parametrize(
    ("target", "stale"),
    [
        ("up-dev-db", False),
        ("up-prod-db", False),
        ("up-prod-db", True),
        ("up-ephemeral-db", False),
        ("up-ephemeral-db", True),
        ("restart-prod", True),
        ("restart-prod-db", True),
    ],
)
@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_lifecycle_validates_before_changing_services(
    target: str, stale: bool, profile: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = target.split("-")[1]
    env_files = {name: tmp_path / f"{name}.env" for name in ("dev", "prod", "ephemeral")}
    env_files["dev"].write_text("HOST_INGRESS=0\n")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "a" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE={profile}\nRELEASE_REVISION={'0' * 40 if stale else revision}\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\n"
    )
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        "  version*) echo linux/arm64 ;;\n"
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    config = json.loads(
        prepared_prod_config(
            {
                "backend": {"image": image},
                "nginx": {"image": image},
                "db": {"image": "test/db@" + image},
            },
            revision,
        )
    )
    if profile == "server-rendered-django":
        config["services"]["app"] = config["services"].pop("backend")
        config["services"]["web"] = config["services"].pop("nginx")
    monkeypatch.setenv("COMPOSE_JSON", json.dumps(config))
    private = env_files[environment]
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\nDEPLOYMENT_STATE_PATH={state}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        f"SCAFFOLD_PROFILE={profile}\nSCAFFOLD_BACKUP_PROFILE=none\n"
        f"HOST_INGRESS={0 if environment == 'dev' else 1}\nREQUIRE_RELEASE_VALIDATION={int(environment == 'prod')}\n"
    )
    result = subprocess.run(
        [
            "make",
            target,
            f"SCAFFOLD_PROFILE={profile}",
            "SCAFFOLD_BACKUP_PROFILE=none",
            *(f"{name.upper()}_ENV_FILE={path}" for name, path in env_files.items()),
            f"RELEASE_FILE={manifest}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    calls = log.read_text().splitlines()
    assert (result.returncode != 0) == stale, result.stderr
    if stale:
        assert len(calls) == 1 and calls[0].endswith("config --format json")
    else:
        assert len(calls) == 4
        assert (str(manifest) in calls[0]) == (environment != "dev")
        assert calls[2].endswith(" test/db@" + image)
        assert calls[3].endswith(" up -d --wait --no-deps --no-build --pull never db")


def test_database_only_startup_rejects_unconfigured_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = tmp_path / "dev.env"
    private.write_text(
        "COMPOSE_PROJECT_NAME=tenant-dev\nAPPLICATION_SOURCE=checkout\n"
        "SCAFFOLD_PROFILE=react-vite\nSCAFFOLD_BACKUP_PROFILE=none\nDATABASE_URL=sqlite:///db.sqlite3\n"
    )
    docker = tmp_path / "docker"
    log = tmp_path / "docker.log"
    docker.write_text(
        '#!/bin/sh\necho "$*" >> "$DOCKER_LOG"\nprintf \'{"services":{"backend":{}}}\\n\'\n'
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    result = subprocess.run(
        ["make", "up-dev-db", f"DEV_ENV_FILE={private}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "does not include service db" in result.stderr
    calls = log.read_text().splitlines()
    assert len(calls) == 1 and calls[0].endswith("config --format json")


@pytest.mark.parametrize(
    ("environment", "profile", "failure"),
    [
        ("dev", "react-vite", ""),
        ("prod", "server-rendered-django", ""),
        ("ephemeral", "react-vite", ""),
        ("dev", "server-rendered-django", "confirmation"),
        ("prod", "react-vite", "snapshot"),
        ("prod", "react-vite", "stop"),
        ("ephemeral", "server-rendered-django", "database"),
    ],
)
def test_restore_uses_prepared_runtime_and_stops_writers(
    environment: str, profile: str, failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "a" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE={profile}\nRELEASE_REVISION={revision}\n"
        + "".join(f"RELEASE_{role}_IMAGE={image}\n" for role in ("BACKEND", "WEB", "BACKUP"))
    )
    application = "backend" if profile == "react-vite" else "app"
    config = json.loads(
        prepared_prod_config(
            {
                "backend": {"image": image},
                "nginx": {"image": image},
                "db": {"image": "test/db@" + image},
                "backup": {"image": image},
                "backup-init": {"image": image},
            },
            revision,
        )
    )
    if profile == "server-rendered-django":
        config["services"]["app"] = config["services"].pop("backend")
        config["services"]["web"] = config["services"].pop("nginx")
    if environment == "prod":
        config["services"]["monitor"] = {"image": image}
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        f"SCAFFOLD_PROFILE={profile}\nSCAFFOLD_BACKUP_PROFILE=immutable-backup\n"
        "DATABASE_URL=postgresql://app:fake@db:5432/app\n"
        f"HOST_INGRESS={int(environment != 'dev')}\nDEV_COMPOSE_PROFILES=--profile backup\n"
    )
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        '  *"config --services"|*"config --no-interpolate --services") printf "%s\\n" "$COMPOSE_SERVICES" ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"stop backup") [ "$FAILURE" != stop ] ;;\n'
        '  *"up -d --wait"*) [ "$FAILURE" != database ] ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("COMPOSE_JSON", json.dumps(config))
    monkeypatch.setenv("COMPOSE_SERVICES", "\n".join(config["services"]))
    monkeypatch.setenv("FAILURE", failure)
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    snapshot = "b" * 64
    result = subprocess.run(
        [
            "make",
            f"restore-{environment}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
            f"CONFIRM={'wrong' if failure == 'confirmation' else f'restore-{environment}'}",
            f"BACKUP_SNAPSHOT={'latest' if failure == 'snapshot' else snapshot}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    if failure in ("confirmation", "snapshot"):
        assert not log.exists()
        return
    calls = log.read_text().splitlines()
    mutations = [
        call for call in calls if " run --rm " in call or " stop " in call or " up -d " in call
    ]
    writers = [application, *(["monitor"] if environment == "prod" else []), "backup"]
    assert mutations[0].endswith("run --rm --no-deps --pull never backup-init")
    assert mutations[1 : 1 + len(writers)] == [
        f"compose --project-name tenant-{environment} stop {writer}" for writer in writers
    ]
    if failure == "stop":
        assert len(mutations) == 1 + len(writers)
        return
    assert mutations[1 + len(writers)].endswith("up -d --wait --no-deps --no-build --pull never db")
    if failure == "database":
        assert len(mutations) == 2 + len(writers)
        return
    assert mutations[-1].endswith(
        f"--pull never -e BACKUP_RESTORE_CONFIRMATION=restore-production-database "
        f"-e BACKUP_RESTORE_SNAPSHOT={snapshot} backup restore"
    )
    assert len(mutations) == 3 + len(writers)


def write_promotion_evidence(
    manifest: Path, revision: str, images: dict[str, str], scenario: str
) -> None:
    app_images = {role: images[role] for role in ("backend", "web")}
    if scenario.startswith("unused-backup"):
        images = {**images, "worker": "sha256:" + "9" * 64}
        app_images["worker"] = images["worker"]
    records: dict[str, dict[str, object]] = {
        "source-check": {"schema": 1, "source": "source-checks"},
        "image-check": {"schema": 1, "image_ids": images, "platform": "linux/arm64"},
        "integration-check": {"image_ids": app_images},
        "runtime-check": {"image_ids": app_images},
    }
    records.pop(scenario, None)
    if scenario == "unused-backup-missing-web":
        records["image-check"]["image_ids"] = {k: v for k, v in images.items() if k != "web"}
    if scenario == "unused-backup-stale-web":
        records["image-check"]["image_ids"] = {**images, "web": images["backend"]}
    if scenario == "stale-integration":
        records["integration-check"] = {"image_ids": {**app_images, "web": "sha256:" + "1" * 64}}
    for name, fields in records.items():
        manifest.with_name(f"{revision}-{name}.json").write_text(
            json.dumps({"revision": revision, "profile": "react-vite", **fields})
        )


@pytest.mark.parametrize(
    ("environment", "profile", "selection", "failure"),
    [
        ("dev", "server-rendered-django", "application", ""),
        ("prod", "react-vite", "application", ""),
        ("ephemeral", "react-vite", "application", ""),
        ("dev", "react-vite", "application", "migration"),
        ("prod", "react-vite", "application", "source-check"),
        ("dev", "react-vite", "custom-service", ""),
        ("prod", "react-vite", "nginx", ""),
        ("ephemeral", "react-vite", "nginx", ""),
        ("dev", "react-vite", "unknown-service", "unknown"),
    ],
)
def test_selected_startup_uses_normal_application_or_service_workflow(
    environment: str,
    profile: str,
    selection: str,
    failure: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "a" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE={profile}\nRELEASE_REVISION={revision}\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\n"
    )
    write_promotion_evidence(manifest, revision, {"backend": image, "web": image}, failure)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    private = tmp_path / f"{environment}.env"
    private.write_text(
        f"COMPOSE_PROJECT_NAME=tenant-{environment}\nDEPLOYMENT_STATE_PATH={state}\n"
        f"APPLICATION_SOURCE={'checkout' if environment == 'dev' else 'release'}\n"
        f"SCAFFOLD_PROFILE={profile}\nSCAFFOLD_BACKUP_PROFILE=none\n"
        f"HOST_INGRESS={int(environment != 'dev')}\nREQUIRE_RELEASE_VALIDATION={int(environment == 'prod')}\n"
    )
    config = json.loads(
        prepared_prod_config(
            {
                "backend": {"image": image},
                "nginx": {"image": image},
                "db": {"image": "test/db@" + image},
            },
            revision,
        )
    )
    application = "app" if profile == "server-rendered-django" else "backend"
    if profile == "server-rendered-django":
        config["services"]["app"] = config["services"].pop("backend")
        config["services"]["web"] = config["services"].pop("nginx")
    if environment == "dev":
        config["services"]["custom-service"] = {"build": {"context": "."}}
    service = application if selection == "application" else selection
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        '  *"config --images custom-service") echo local/custom:dev ;;\n'
        f'  *"config --images") echo {image} ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"app.manage migrate") [ "$FAILURE" != migration ] ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("COMPOSE_JSON", json.dumps(config))
    monkeypatch.setenv("FAILURE", failure)
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    result = subprocess.run(
        [
            "make",
            f"{'restart' if failure == 'source-check' else 'up'}-{environment}-{service}",
            f"{environment.upper()}_ENV_FILE={private}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    calls = log.read_text().splitlines()
    mutations = [
        call for call in calls if " up -d " in call or " run --rm " in call or " stop " in call
    ]
    if failure in ("source-check", "unknown"):
        assert not mutations
    elif selection == "application":
        assert any(call.endswith("up -d --wait --no-build --pull never db") for call in mutations)
        assert any(
            call.endswith(f"{application} python -m app.manage migrate") for call in mutations
        )
        if failure == "migration":
            assert mutations[-1].endswith("app.manage migrate")
        else:
            assert mutations[-1].endswith(f"up -d --no-deps --no-build --pull never {application}")
        records = list((state / "deployments").glob("*.json"))
        assert len(records) == 1
        assert json.loads(records[0].read_text())["outcome"] == (
            "failed" if failure else "succeeded"
        )
    else:
        assert len(mutations) == 1
        assert mutations[0].endswith(f"up -d --wait --no-deps --no-build --pull never {service}")
    if selection == "custom-service":
        assert any(call.endswith("config --images custom-service") for call in calls)
        assert any(
            call.startswith("image inspect ") and call.endswith("local/custom:dev")
            for call in calls
        )


def assert_same_release_starts_without_evidence(
    command: list[str], manifest: Path, revision: str, scenario: str
) -> None:
    if scenario:
        return
    for evidence in manifest.parent.glob(f"{revision}-*-check.json"):
        evidence.unlink()
    restart = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert restart.returncode == 0, restart.stderr


@pytest.mark.parametrize(
    "failure",
    [
        "",
        "revision",
        "override",
        "runtime-revision",
        "missing",
        "mutable-dependency",
        "architecture",
        "state",
        "state-permissions",
        "migration",
        "unused-backup",
        "unused-backup-missing-web",
        "unused-backup-stale-web",
        "backup",
        "backup-same-revision",
        "backup-failure",
        "backup-retention-failure",
        "backup-missing-pin",
        "source-check",
        "restart-source-check",
        "image-check",
        "integration-check",
        "runtime-check",
        "stale-integration",
    ],
)
def test_up_prod_checks_local_images_before_starting_services(
    failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    backend = "sha256:" + "a" * 64
    web = "sha256:" + "b" * 64
    database = "sha256:" + "c" * 64
    previous_database = "sha256:" + "d" * 64
    with_backup = failure.startswith("backup")
    release_has_backup = with_backup or failure.startswith("unused-backup")
    backup_image = "sha256:" + "e" * 64
    expected_images = {"backend": backend, "web": web}
    expected_images.update({"backup": backup_image} if with_backup else {})
    manifest = tmp_path / "release.env"
    recorded_revision = "0" * 40 if failure == "revision" else revision
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={recorded_revision}\n"
        f"RELEASE_BACKEND_IMAGE={backend}\nRELEASE_WEB_IMAGE={web}\n"
        + (
            f"RELEASE_BACKUP_IMAGE={backup_image}\n"
            if release_has_backup and failure != "backup-missing-pin"
            else ""
        )
    )
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        '  image*"--format {{.Id}} "*) for reference do :; done; printf "%s\\n" "$reference" ;;\n'
        '  "image save"*) [ "$FAILURE" != backup-retention-failure ] && touch "$4" ;;\n'
        '  image*"test/db@"*)\n'
        '    case "$FAILURE" in\n'
        "      missing) exit 1 ;;\n"
        f"      architecture) echo linux/amd64 {database}; exit 0 ;;\n"
        "    esac\n"
        f"    echo linux/arm64 {database} ;;\n"
        '  image*) for reference do :; done; printf "linux/arm64 %s\\n" "$reference" ;;\n'
        '  *"ps -q backend") echo backend-container ;;\n'
        f'  *"{{{{.Image}}}}"*) echo {backend} ;;\n'
        f'  *"{{{{json .Config.Env}}}}"*) echo \'["RELEASE_REVISION={revision}"]\' ;;\n'
        '  *"backup scaffold-backup once")\n'
        '    [ "$FAILURE" != backup-failure ] || exit 23\n'
        '    for arg do case "$arg" in BACKUP_RELEASE_REVISION=*) echo "BACKUP_SNAPSHOT_REVISION=${arg#*=}" ;; esac; done\n'
        '    printf "BACKUP_SNAPSHOT_ID=%064d\\n" 1 ;;\n'
        '  *"app.manage migrate")\n'
        '    grep -q \'"outcome": "pending"\' "$ATTEMPT_RECORD_DIR"/*.json || exit 99\n'
        '    if [ "$FAILURE" = backup ]; then\n'
        '      grep -q \'"snapshot":\' "$ATTEMPT_RECORD_DIR"/*.json || exit 98\n'
        "    fi\n"
        '    [ "$FAILURE" != migration ] ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("FAILURE", failure)
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    monkeypatch.setenv(
        "COMPOSE_JSON",
        prepared_prod_config(
            {
                "backend": {
                    "image": "test/backend:latest" if failure == "override" else backend,
                },
                "nginx": {"image": web},
                "db": {
                    "image": "test/db:16"
                    if failure == "mutable-dependency"
                    else "test/db@sha256:" + "f" * 64
                },
                **(
                    {name: {"image": backup_image} for name in ("backup", "backup-init")}
                    if with_backup
                    else {}
                ),
            },
            "local" if failure == "runtime-revision" else revision,
        ),
    )
    project = "recorded-tenant"
    state = tmp_path / "state"
    private = tmp_path / "prod.env"
    private.write_text(
        f"PROJECT_NAME={project}\nCOMPOSE_PROJECT_NAME={project}-prod\nAPPLICATION_SOURCE=release\n"
        f"DEPLOYMENT_STATE_PATH={state / project / 'prod'}\n"
        "SCAFFOLD_PROFILE=react-vite\nREQUIRE_RELEASE_VALIDATION=1\n"
        f"SCAFFOLD_BACKUP_PROFILE={'immutable-backup' if with_backup else 'none'}\nHOST_INGRESS=1\n"
    )
    if failure != "state":
        (state / project / "prod").mkdir(
            parents=True, mode=0o755 if failure == "state-permissions" else 0o700
        )
    entries = state / project / "prod" / "deployments"
    monkeypatch.setenv("ATTEMPT_RECORD_DIR", str(entries))
    previous_revision = (
        subprocess.check_output(["git", "rev-parse", "HEAD^"], cwd=ROOT, text=True).strip()
        if with_backup and failure != "backup-same-revision"
        else revision
    )
    previous = {
        "revision": previous_revision,
        "images": expected_images,
        "runtime_images": {
            "db": {
                "id": previous_database,
                "reference": "test/db@sha256:" + "1" * 64,
                "platform": "linux/arm64",
            },
        },
    }
    if with_backup:
        entries.mkdir()
        manifest.with_name(f"{previous_revision}.env").write_text(
            manifest.read_text().replace(revision, previous_revision)
        )
        write_promotion_evidence(manifest, previous_revision, expected_images, "")
        image_evidence = manifest.with_name(f"{previous_revision}-image-check.json")
        runtime_evidence = manifest.with_name(f"{previous_revision}.runtime-check.json")
        manifest.with_name(f"{previous_revision}-runtime-check.json").replace(runtime_evidence)
        (entries / "0.json").write_text(
            json.dumps(
                {
                    **previous,
                    "compose_project": f"{project}-prod",
                    "outcome": "succeeded",
                }
            )
        )
    checked_images = (
        {**expected_images, "backup": backup_image} if release_has_backup else expected_images
    )
    write_promotion_evidence(manifest, revision, checked_images, failure.removeprefix("restart-"))
    state_args = [f"DEPLOYMENT_STATE_DIR={state}", f"PROJECT_NAME={project}"]
    command = [
        "make",
        "restart-prod" if failure == "restart-source-check" else "up-prod",
        "SCAFFOLD_PROFILE=react-vite",
        f"SCAFFOLD_BACKUP_PROFILE={'immutable-backup' if with_backup else 'none'}",
        f"RELEASE_FILE={manifest}",
        f"PROD_ENV_FILE={private}",
        *state_args,
    ]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    expected_failure = failure not in ("", "backup", "backup-same-revision", "unused-backup")
    assert (result.returncode != 0) == expected_failure, result.stderr
    calls = log.read_text() if log.exists() else ""
    assert "\nbuild " not in calls
    assert " pull backend " not in calls
    history = subprocess.check_output(
        ["make", "--no-print-directory", "history-prod", f"PROD_ENV_FILE={private}", *state_args],
        cwd=ROOT,
        text=True,
    )
    records = json.loads(history)
    if failure in ("backup-failure", "backup-retention-failure"):
        assert "app.manage migrate" not in calls
        assert records[-1]["outcome"] == "failed"
        if failure == "backup-retention-failure":
            assert "backup scaffold-backup once" not in calls
            assert not list((entries.parent / "releases").iterdir())
    elif expected_failure and failure != "migration":
        assert len(records) == int(with_backup)
        diagnostic = {
            "runtime-revision": "backend must report the recorded release revision",
            "source-check": "Run make check.",
            "restart-source-check": "Run make check.",
            "image-check": "Run make image-check.",
            "integration-check": "Run make integration-test-ephemeral.",
            "runtime-check": "Run make verify-ephemeral.",
            "stale-integration": "Run make integration-test-ephemeral.",
        }.get(failure, "")
        assert diagnostic in result.stderr
        assert " down " not in calls
        assert " up -d" not in calls
        assert " run --rm" not in calls
    else:
        dependency = "backup" if with_backup else "db"
        assert f" up -d --wait --no-build --pull never {dependency}" in calls
        assert " run --rm --no-deps --pull never backend python -m app.manage migrate" in calls
        assert ("up -d --no-build --pull never" in calls) == (not expected_failure)
        if with_backup and not expected_failure:
            assert calls.index("backup scaffold-backup pause") < calls.index("app.manage migrate")
            assert calls.index("up -d --no-build --pull never") < calls.index(
                "backup scaffold-backup record-release"
            )
            assert calls.rstrip().endswith(
                f"BACKUP_RELEASE_REVISION={revision} -e BACKUP_BACKEND_IMAGE={backend} backup scaffold-backup record-release"
            )
        assert "\n  {\n" in history
        entry = records[-1]
        assert entry["revision"] == revision
        assert entry["images"] == expected_images
        assert entry["runtime_images"]["db"]["id"] == database
        assert entry["compose_project"] == f"{project}-prod"
        assert entry["outcome"] == ("failed" if expected_failure else "succeeded")
        if failure == "backup":
            backup = "backup scaffold-backup once"
            assert "-e BACKUP_ROLLBACK_TAG=rollback:" in calls
            assert "-e BACKUP_PREVIOUS_ROLLBACK_TAG=" in calls
            assert calls.index(backup) < calls.index("app.manage migrate")
            artifact_path = entries.parent / entry["previous"]["artifacts"]
            assert entry["previous"]["revision"] == previous_revision
            assert entry["previous"]["images"] == previous["images"]
            assert (artifact_path / "source.tar").is_file()
            assert (artifact_path / "images.tar").is_file()
            assert (
                json.loads((artifact_path / "runtime-images.json").read_text())
                == (previous["runtime_images"])
            )
            saved = next(line for line in calls.splitlines() if line.startswith("image save"))
            assert previous_database in saved
            assert database not in saved
            assert (artifact_path / "image-check.json").read_bytes() == image_evidence.read_bytes()
            assert (
                artifact_path / "runtime-check.json"
            ).read_bytes() == runtime_evidence.read_bytes()
            for name in ("source-check", "integration-check"):
                assert (artifact_path / f"{name}.json").read_bytes() == manifest.with_name(
                    f"{previous_revision}-{name}.json"
                ).read_bytes()
            assert (artifact_path / "release.env").read_bytes() == (
                manifest.with_name(f"{previous_revision}.env").read_bytes()
            )
            assert entry["snapshot"] == f"{1:064d}"
            assert entry["rollback_tag"].startswith("rollback:")
        if failure == "backup-same-revision":
            assert "backup scaffold-backup once" in calls
            assert entry["snapshot"] == f"{1:064d}"
            assert "previous" not in entry
        (record,) = (path for path in entries.glob("*.json") if path.name != "0.json")
        assert record.stat().st_mode & 0o777 == 0o600
    assert_same_release_starts_without_evidence(command, manifest, revision, failure)


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_runtime_inventory_includes_optional_services(profile: str) -> None:
    output = dry_run(profile, "release-bundle-config", "PROD_ENV_FILE=/tmp/private-production.env")
    assert "--profile '*' config --format json" in output
    assert "PROD_ENV_FILE=/tmp/private-production.env" in output


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
@pytest.mark.parametrize(
    ("backup_profile", "missing_digest"),
    [
        ("none", ""),
        ("immutable-backup", ""),
        ("immutable-backup", "web"),
        ("immutable-backup", "backup"),
    ],
)
def test_push_records_all_enabled_release_digests(
    profile: str,
    backup_profile: str,
    missing_digest: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  push) printf "%s\\n" "$2" >> "$PUSH_LOG" ;;\n'
        '  image) printf "another.example/tenant@sha256:%s\\n" "$DIGEST"; case "$4" in\n'
        '    *-"$MISSING_DIGEST":*) exit 0 ;;\n'
        '  esac; printf "%s@sha256:%s\\n" "$(echo "$4" | cut -d: -f1)" "$DIGEST" ;;\n'
        "  *) exit 1 ;;\nesac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "pushes"
    manifest = tmp_path / "release.env"
    manifest.write_text("previous manifest\n")
    digest = "b" * 64
    revision = "a" * 40
    prefix = "registry.example/tenant"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("PUSH_LOG", str(log))
    monkeypatch.setenv("MISSING_DIGEST", missing_digest)
    monkeypatch.setenv("DIGEST", digest)

    result = subprocess.run(
        [
            "make",
            "publish",
            f"SCAFFOLD_PROFILE={profile}",
            f"SCAFFOLD_BACKUP_PROFILE={backup_profile}",
            f"RELEASE_REVISION={revision}",
            f"RELEASE_IMAGE_PREFIX={prefix}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    expected_pushes = [
        f"{prefix}-backend:{revision}",
        f"{prefix}-web:{revision}",
    ]
    if backup_profile == "immutable-backup":
        expected_pushes.append(f"{prefix}-backup:{revision}")
    assert log.read_text().splitlines() == expected_pushes
    assert (result.returncode != 0) == bool(missing_digest)
    expected = (
        "previous manifest\n"
        if missing_digest
        else (
            f"SCAFFOLD_PROFILE={profile}\n"
            f"RELEASE_REVISION={revision}\n"
            f"RELEASE_IMAGE_PREFIX={prefix}\n"
            f"RELEASE_BACKEND_IMAGE={prefix}-backend@sha256:{digest}\n"
            f"RELEASE_WEB_IMAGE={prefix}-web@sha256:{digest}\n"
        )
    )
    if backup_profile == "immutable-backup" and not missing_digest:
        expected += f"RELEASE_BACKUP_IMAGE={prefix}-backup@sha256:{digest}\n"
    assert manifest.read_text() == expected


@pytest.mark.parametrize("failure", [None, "revision", "platform", "user"])
@pytest.mark.parametrize("include_backup", [False, True])
def test_local_manifest_pins_verified_images_or_preserves_previous_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None, include_backup: bool
) -> None:
    spec = importlib.util.spec_from_file_location(
        "record_local_release", ROOT / "scripts/record_local_release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    revision = "a" * 40
    labels = {"org.opencontainers.image.revision": revision}
    image = {
        "Id": "sha256:" + "b" * 64,
        "Os": "linux",
        "Architecture": "arm64",
        "Config": {"Labels": labels, "User": "root" if failure == "user" else "app"},
    }
    if failure == "revision":
        labels["org.opencontainers.image.revision"] = "c" * 40
    if failure == "platform":
        image["Architecture"] = "amd64"
    monkeypatch.setattr(
        module.subprocess,
        "check_output",
        lambda command, **kwargs: json.dumps(
            [
                {**image, "Config": {"Labels": labels, "User": "scaffold-backup"}}
                if command[-1] == "backup:commit"
                else image
            ]
        ),
    )
    output = tmp_path / "release.env"
    output.write_text("previous release\n")
    options = argparse.Namespace(
        revision=revision,
        profile="react-vite",
        prefix="local/dev-scaffold",
        backend="backend:commit",
        web="web:commit",
        backup="backup:commit" if include_backup else None,
        backend_user="app",
        web_user=None,
        platform="linux/arm64",
        output=str(output),
    )
    if failure:
        with pytest.raises(ValueError):
            module.record(options)
        assert output.read_text() == "previous release\n"
    else:
        module.record(options)
        assert f"RELEASE_BACKEND_IMAGE={image['Id']}" in output.read_text()
        assert f"RELEASE_WEB_IMAGE={image['Id']}" in output.read_text()
        assert (f"RELEASE_BACKUP_IMAGE={image['Id']}" in output.read_text()) == include_backup
        assert output.stat().st_mode & 0o077 == 0
