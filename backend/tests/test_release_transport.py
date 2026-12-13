from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))


@pytest.mark.parametrize("failure", ["", "snapshot", "download", "confirmation"])
def test_rollback_validates_pair_before_database_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    commit = "a" * 40
    snapshot = "b" * 64
    image = "sha256:" + "c" * 64
    checkout = tmp_path / "checkout"
    releases = checkout / "deploy/releases"
    releases.mkdir(parents=True)
    (releases / f"{commit}.env").write_text(f"RELEASE_BACKEND_IMAGE={image}\n")
    state = tmp_path / "state"
    directory = state / "tenant/prod"
    directory.mkdir(parents=True, mode=0o700)
    artifacts = "releases/" + "d" * 32
    retained = directory / artifacts
    retained.mkdir(parents=True)
    (retained / "release.env").write_text("SCAFFOLD_PROFILE=server-rendered-django\n")
    entries = directory / "deployments"
    entries.mkdir()
    (entries / "old.json").write_text(
        json.dumps(
            {
                "compose_project": "tenant-prod",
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
    git.write_text('#!/bin/sh\n[ "$1" = status ] || echo "$1" >> "$ROLLBACK_LOG"\n')
    make = tmp_path / "make"
    make.write_text(
        '#!/bin/sh\necho "$1" >> "$ROLLBACK_LOG"\n'
        'case " $* " in *" SCAFFOLD_PROFILE=server-rendered-django "*) ;; *) exit 2 ;; esac\n'
        'if [ "$1" = .check-rollback-snapshot ]; then\n'
        '  case " $* " in *" RELEASE_FILE=$RETAINED_MANIFEST "*) ;; *) exit 2 ;; esac\n'
        "fi\n"
        'case "$1:$FAILURE" in .check-rollback-snapshot:snapshot|download:download) exit 1 ;; esac\n'
    )
    git.chmod(0o755)
    make.chmod(0o755)
    log = tmp_path / "rollback.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("ROLLBACK_LOG", str(log))
    monkeypatch.setenv("RETAINED_MANIFEST", str(retained / "release.env"))
    monkeypatch.setenv("FAILURE", failure)
    confirm = "" if failure == "confirmation" else "rollback-prod"
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "scripts/rollback_prod.py"),
            str(state),
            "tenant",
            "tenant-prod",
            str(make),
            "--confirm",
            confirm,
        ],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (not failure), result.stderr
    expected = {
        "confirmation": [],
        "snapshot": [".check-rollback-snapshot"],
        "download": [".check-rollback-snapshot", "switch", "download"],
        "": [
            ".check-rollback-snapshot",
            "switch",
            "download",
            "image-check",
            ".check-prod-restart",
            "restore-prod",
            "up-prod",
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
    "source", ["cached", "retained", "archived", "published", "wrong-platform", "identity-mismatch"]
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
    manifest = (dest if source in ("cached", "identity-mismatch") else artifact) / f"{commit}.env"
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
    if source in ("retained", "archived"):
        directory = state / "tenant/prod"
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
        'if [ "$DOWNLOAD_TEST_SOURCE" = identity-mismatch ]; then echo \'{"workflow_runs":[]}\'; exit; fi; '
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
    if source == "identity-mismatch":
        monkeypatch.setenv("RELEASE_IDENTITY", "0" * 64)
    docker_log = tmp_path / "docker.log"
    monkeypatch.setenv("DOCKER_LOG", str(docker_log))
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    selected = dest / f"{commit}.env"
    previous_manifest = selected.read_bytes() if selected.exists() else None
    result = subprocess.run(
        [
            "make",
            "download",
            "SCAFFOLD_PROFILE=react-vite",
            "SCAFFOLD_BACKUP_PROFILE=none",
            "PROJECT_NAME=tenant",
            f"DEPLOYMENT_STATE_DIR={state}",
            f"RELEASE_FILE={selected}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (source not in ("wrong-platform", "identity-mismatch")), (
        result.stderr
    )
    if source == "identity-mismatch":
        assert (
            "checkout release: release images differ from the selected backup's release identity"
            in result.stderr
        )
        assert "published release: no successful main release" in result.stderr
        assert selected.read_bytes() == previous_manifest
        assert log.exists()
        return
    assert selected.is_file() == (source != "wrong-platform")
    assert log.exists() == (not local)
    if log.exists():
        assert f"head_sha={commit}" in log.read_text()
    pulls = [line for line in docker_log.read_text().splitlines() if line.startswith("pull ")]
    assert len(pulls) == (2 if source == "published" else 0)
    assert ("image load --input " in docker_log.read_text()) == (source == "archived")


@pytest.mark.parametrize("compose_succeeds", [True, False])
@pytest.mark.parametrize(
    ("environment", "keep_records"), [("prod", False), ("ephemeral", False), ("prod", True)]
)
def test_remove_environment_clears_only_owned_release_state(
    tmp_path: Path, compose_succeeds: bool, environment: str, keep_records: bool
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
    for path in (*evidence, *removed, *kept):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    directory.chmod(0o700)
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "scripts/deployment_history.py"),
            str(state),
            "tenant",
            "--environment",
            environment,
            *(["--keep-release-records"] if keep_records else []),
            "--remove",
            "true" if compose_succeeds else "false",
        ],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == compose_succeeds, result.stderr
    records_removed = compose_succeeds and not keep_records
    assert all(path.exists() != records_removed for path in removed)
    assert all(path.exists() == (environment != "prod" or not records_removed) for path in evidence)
    assert all(path.exists() for path in kept)


def test_rm_prod_requires_confirmation_and_uses_production_compose() -> None:
    rejected = subprocess.run(
        ["make", "rm-prod", "CONFIRM="], cwd=ROOT, capture_output=True, text=True
    )
    assert rejected.returncode != 0
    assert 'make rm-prod CONFIRM="containers release-records env"' in rejected.stderr
    assert "makefile-workflows.md#production-cleanup" in rejected.stderr
    output = dry_run(
        "react-vite",
        "rm-prod",
        "CONFIRM=containers release-records env",
        "PROJECT_NAME=tenant",
        "PROD_ENV_FILE=deploy/.env.prod",
        "RELEASE_FILE=/nonexistent/release.env",
    )
    assert "COMPOSE_PROJECT_NAME=tenant-prod" in output
    assert "down --remove-orphans" in output
    assert "down -v" not in output
    assert "remove_publication.py" not in output
    assert "rm -f -- deploy/.env.prod" in output
    assert "/nonexistent/release.env" not in output
    custom = dry_run("react-vite", "rm-prod", "CONFIRM=env", "PROD_ENV_FILE=/custom/prod.env")
    assert "rm -f" not in custom
    explicit = dry_run("react-vite", "rm-prod", "CONFIRM=containers volumes published-backups")
    assert "--keep-release-records --remove" in explicit
    assert "down -v --remove-orphans" in explicit
    assert 'scripts/remove_publication.py" prod' in explicit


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
        services["backup"]["environment"] = {
            **database,
            "RESTIC_REPOSITORY": "/backups",
            "RESTIC_PASSWORD": "fake",
        }
    return json.dumps({"services": services})


@pytest.mark.parametrize("mode", ["resume", "backup-fails"])
def test_uncertain_deployment_takes_backup_before_retry(tmp_path: Path, mode: str) -> None:
    state = tmp_path / "tenant" / "prod"
    state.mkdir(parents=True, mode=0o700)
    entries = state / "deployments"
    entries.mkdir()
    previous = "a" * 40
    (entries / "previous.json").write_text(
        json.dumps({"revision": previous, "compose_project": "tenant-prod", "outcome": "failed"})
    )
    manifest = tmp_path / "release.env"
    target = "b" * 40
    manifest.write_text(
        f"RELEASE_REVISION={target}\n"
        + "".join(
            f"RELEASE_{role}_IMAGE=sha256:{'c' * 64}\n" for role in ("BACKEND", "WEB", "BACKUP")
        )
    )
    make = tmp_path / "make"
    make.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-o" ]; then\n'
        f"  [ '{mode}' != backup-fails ] || exit 1\n"
        '  printf "BACKUP_SNAPSHOT_ID=%064d\\n" 1\n'
        '  touch "$0.backed-up"\n'
        "else\n"
        '  test -f "$0.backed-up" && touch "$0.deployed"\n'
        "fi\n"
    )
    make.chmod(0o755)
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "scripts/deployment_history.py"),
            str(tmp_path),
            "tenant",
            "--manifest",
            str(manifest),
            "--compose-project",
            "tenant-prod",
            "--backup",
            "--deploy",
            str(make),
        ],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == (mode == "resume"), result.stderr
    assert make.with_suffix(".deployed").exists() == (mode == "resume")
    (record,) = entries.glob("[0-9]*.json")
    logged = json.loads(record.read_text())
    assert logged["revision"] == target
    assert logged["resumed_after"] == previous
    assert logged.get("snapshot") == (f"{1:064d}" if mode == "resume" else None)
    assert logged["deployment_started"] == (mode == "resume")
    assert "\n  make history-prod\n" in result.stdout


def test_up_prod_recommends_build_before_calling_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\necho 'unexpected Docker call' >&2\nexit 1\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    manifest = tmp_path / "missing.env"
    result = subprocess.run(
        ["make", "up-prod", "HOST_INGRESS=1", f"RELEASE_FILE={manifest}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert f"Release manifest missing: {manifest}" in result.stderr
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
    return subprocess.run(
        [
            "make",
            "--no-print-directory",
            "--dry-run",
            f"SCAFFOLD_PROFILE={profile}",
            target,
            *options,
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_release_build_targets_platform_and_labels_exact_revision(profile: str) -> None:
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
    if profile == "server-rendered-django":
        assert "profiles/server-rendered-django/release.compose.yml" in runtime_preparation
        assert "profiles/server-rendered-django/standalone.compose.yml" in runtime_preparation
    else:
        assert "deploy/docker-compose.prod.yml" in runtime_preparation
    assert f"test \"$head\" = '{revision}'" in output
    assert output.count('--label org.opencontainers.image.revision="$head"') == 2


@pytest.mark.parametrize(
    "change", ["clean", "tracked", "staged", "untracked", "wrong-revision", "inherited-revision"]
)
def test_build_checks_revision_and_uses_committed_context(
    change: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    files = (
        "Makefile",
        ".scaffold-profile",
        ".gitignore",
        "backend/Dockerfile",
        "profiles/react-vite/profile.mk",
        "profiles/release-transport.mk",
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
    if change == "inherited-revision":
        monkeypatch.setenv("RELEASE_REVISION", "0" * 40)
    result = subprocess.run(command, cwd=checkout, capture_output=True, text=True)
    assert result.returncode != 0
    assert log.exists() == (change in {"clean", "inherited-revision"}), result.stderr
    if change in {"clean", "inherited-revision"}:
        assert "Error 23" in result.stderr
    elif change == "wrong-revision":
        assert "RELEASE_REVISION must match HEAD" in result.stderr
    else:
        assert "Commit changes before building" in result.stderr


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_normal_release_keeps_native_build_and_pull_behavior(profile: str) -> None:
    assert "--platform" not in dry_run(profile, "build", "RELEASE_PLATFORM=")
    output = dry_run(profile, "deploy-release", "COMPOSE=$(COMPOSE_PROD)")
    assert "pull " in output
    assert output.index("pull ") < output.index("up -d")


@pytest.mark.parametrize("backup_fails", [False, True])
def test_standalone_migration_requires_a_backup(
    backup_fails: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "a" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={revision}\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\nRELEASE_BACKUP_IMAGE={image}\n"
    )
    state = tmp_path / "state"
    (state / "migration-test" / "prod").mkdir(parents=True, mode=0o700)
    log = tmp_path / "docker.log"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$*" in\n'
        '  *"config --format json") printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        "  version*) echo linux/arm64 ;;\n"
        f"  image*) echo linux/arm64 {image} ;;\n"
        '  *"backup once") [ "$BACKUP_FAILS" = 0 ] || exit 23; printf "BACKUP_SNAPSHOT_ID=%064d\\n" 1 ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.setenv("BACKUP_FAILS", str(int(backup_fails)))
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    monkeypatch.setenv(
        "COMPOSE_JSON",
        prepared_prod_config(
            {
                name: {"image": image}
                for name in ("backend", "nginx", "db", "backup", "backup-init")
            },
            revision,
        ),
    )
    result = subprocess.run(
        [
            "make",
            "-o",
            "prepare-prod",
            "migrate-prod",
            "SCAFFOLD_PROFILE=react-vite",
            "SCAFFOLD_BACKUP_PROFILE=immutable-backup",
            "PROJECT_NAME=migration-test",
            f"DEPLOYMENT_STATE_DIR={state}",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert (result.returncode != 0) == backup_fails, result.stderr
    calls = log.read_text()
    assert "backup once" in calls
    assert "collectstatic" not in calls
    assert not any(line.endswith("up -d --no-build") for line in calls.splitlines())
    (record,) = (state / "migration-test" / "prod" / "deployments").glob("*.json")
    entry = json.loads(record.read_text())
    assert entry["operation"] == "migrate"
    if backup_fails:
        assert "app.manage migrate" not in calls
        assert entry["outcome"] == "failed"
    else:
        migration = "run --rm --no-deps backend python -m app.manage migrate"
        assert calls.index("backup once") < calls.index(migration)
        assert entry["snapshot"] == f"{1:064d}"
        assert entry["outcome"] == "succeeded"


@pytest.mark.parametrize(
    ("target", "stale"), [("up-prod-db", False), ("up-prod-db", True), ("restart-prod", True)]
)
def test_prod_lifecycle_validates_before_changing_services(
    target: str, stale: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    image = "sha256:" + "a" * 64
    manifest = tmp_path / "release.env"
    manifest.write_text(
        f"SCAFFOLD_PROFILE=react-vite\nRELEASE_REVISION={'0' * 40 if stale else revision}\n"
        f"RELEASE_BACKEND_IMAGE={image}\nRELEASE_WEB_IMAGE={image}\n"
    )
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$DOCKER_LOG"\n'
        'case "$1" in\n'
        "  version) echo linux/arm64 ;;\n"
        f"  image) echo linux/arm64 {image} ;;\n"
        '  config) printf "%s\\n" "$COMPOSE_JSON" ;;\n'
        "esac\n"
    )
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("DOCKER_LOG", str(log))
    monkeypatch.delenv("DOCKER_DEFAULT_PLATFORM", raising=False)
    monkeypatch.setenv(
        "COMPOSE_JSON",
        prepared_prod_config(
            {
                "backend": {"image": image},
                "nginx": {"image": image},
                "db": {"image": "test/db@" + image},
            },
            revision,
        ),
    )
    result = subprocess.run(
        [
            "make",
            target,
            "SCAFFOLD_PROFILE=react-vite",
            "SCAFFOLD_BACKUP_PROFILE=none",
            "COMPOSE_PROD=docker",
            f"RELEASE_FILE={manifest}",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    calls = log.read_text().splitlines()
    assert (result.returncode != 0) == stale, result.stderr
    if stale:
        assert calls == ["config --format json"]
    else:
        assert len(calls) == 4
        assert calls[2].endswith(" test/db@" + image)
        assert calls[3] == "up -d --wait --no-deps --no-build --pull never db"


def write_promotion_evidence(
    manifest: Path, revision: str, images: dict[str, str], scenario: str
) -> None:
    app_images = {role: images[role] for role in ("backend", "web")}
    records: dict[str, dict[str, object]] = {
        "source-check": {"schema": 1, "source": "source-checks"},
        "image-check": {"schema": 1, "image_ids": images, "platform": "linux/arm64"},
        "integration-check": {"image_ids": app_images},
        "runtime-check": {"image_ids": app_images},
    }
    records.pop(scenario, None)
    if scenario == "stale-integration":
        records["integration-check"] = {"image_ids": {**app_images, "web": "sha256:" + "1" * 64}}
    for name, fields in records.items():
        manifest.with_name(f"{revision}-{name}.json").write_text(
            json.dumps({"revision": revision, "profile": "react-vite", **fields})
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
    if failure in ("source-check", "restart-source-check"):
        # The operator may have valid source evidence for the real checkout.
        revision = hashlib.sha1(os.fsencode(tmp_path)).hexdigest()
        git = tmp_path / "git"
        git.write_text(
            "#!/bin/sh\n"
            f'if [ "$*" = "rev-parse HEAD" ]; then echo {revision}; exit 0; fi\n'
            'command -p git "$@"\n'
        )
        git.chmod(0o755)
    backend = "sha256:" + "a" * 64
    web = "sha256:" + "b" * 64
    database = "sha256:" + "c" * 64
    previous_database = "sha256:" + "d" * 64
    with_backup = failure.startswith("backup")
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
            if with_backup and failure != "backup-missing-pin"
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
        '  *"backup once")\n'
        '    [ "$FAILURE" != backup-failure ] || exit 23\n'
        '    printf "BACKUP_SNAPSHOT_ID=%064d\\n" 1 ;;\n'
        '  *"app.manage migrate")\n'
        '    grep -q \'"outcome": "pending"\' "$ATTEMPT_RECORD_DIR"/*.json || exit 99\n'
        '    if [ "$FAILURE" = backup ]; then\n'
        '      grep -q \'"snapshot":\' "$ATTEMPT_RECORD_DIR"/*.json || exit 98\n'
        "    fi\n"
        '    [ "$FAILURE" != migration ] ;;\n'
        '  *"up -d --no-build")\n'
        '    printf "%s %s\\n" "$BACKUP_RELEASE_REVISION" "$BACKUP_RELEASE_IDENTITY" '
        '> "$DOCKER_LOG.release" ;;\n'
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
    write_promotion_evidence(manifest, revision, expected_images, failure.removeprefix("restart-"))
    state_args = [f"DEPLOYMENT_STATE_DIR={state}", f"PROJECT_NAME={project}"]
    command = [
        "make",
        "restart-prod" if failure == "restart-source-check" else "up-prod",
        "SCAFFOLD_PROFILE=react-vite",
        f"SCAFFOLD_BACKUP_PROFILE={'immutable-backup' if with_backup else 'none'}",
        f"RELEASE_FILE={manifest}",
        *state_args,
    ]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    expected_failure = failure not in ("", "backup", "backup-same-revision")
    assert (result.returncode != 0) == expected_failure, result.stderr
    calls = log.read_text()
    assert "\nbuild " not in calls
    assert " pull backend " not in calls
    history = subprocess.check_output(
        ["make", "--no-print-directory", "history-prod", *state_args], cwd=ROOT, text=True
    )
    records = json.loads(history)
    if failure in ("backup-failure", "backup-retention-failure"):
        assert "app.manage migrate" not in calls
        assert records[-1]["outcome"] == "failed"
        if failure == "backup-retention-failure":
            assert "backup once" not in calls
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
        assert " up -d --no-build db" in calls
        assert " run --rm --no-deps backend python -m app.manage migrate" in calls
        if expected_failure:
            assert calls.rstrip().endswith("python -m app.manage migrate")
        else:
            assert calls.rstrip().endswith("up -d --no-build")
        assert "\n  {\n" in history
        entry = records[-1]
        assert entry["revision"] == revision
        assert entry["images"] == expected_images
        assert entry["runtime_images"]["db"]["id"] == database
        assert entry["compose_project"] == f"{project}-prod"
        assert entry["outcome"] == ("failed" if expected_failure else "succeeded")
        if failure == "backup":
            backup = next(line for line in calls.splitlines() if line.endswith("backup once"))
            assert (
                calls.index(backup)
                < calls.index(" stop backup")
                < calls.index("app.manage migrate")
            )
            identity = hashlib.sha256(
                json.dumps(expected_images, sort_keys=True).encode()
            ).hexdigest()
            assert (tmp_path / "docker.log.release").read_text().split() == [revision, identity]
            assert "--pull never -e BACKUP_ROLLBACK_TAG -e BACKUP_PREVIOUS_ROLLBACK_TAG" in backup
            assert f"-e BACKUP_RELEASE_REVISION={previous_revision}" in backup
            assert re.search(r"-e BACKUP_RELEASE_IDENTITY=[0-9a-f]{64}", backup)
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
            source_check = json.loads((artifact_path / "source-check.json").read_text())
            assert source_check["revision"] == previous_revision
            assert source_check["profile"] == "react-vite"
            assert source_check["schema"] == 1
            assert source_check["source"] == "source-checks"
            assert (artifact_path / "integration-check.json").read_bytes() == manifest.with_name(
                f"{previous_revision}-integration-check.json"
            ).read_bytes()
            assert (artifact_path / "release.env").read_bytes() == (
                manifest.with_name(f"{previous_revision}.env").read_bytes()
            )
            assert entry["snapshot"] == f"{1:064d}"
            assert entry["rollback_tag"].startswith("rollback:")
        if failure == "backup-same-revision":
            assert "backup once" not in calls
            assert "snapshot" not in entry
        (record,) = (path for path in entries.glob("*.json") if path.name != "0.json")
        assert record.stat().st_mode & 0o777 == 0o600
    assert_same_release_starts_without_evidence(command, manifest, revision, failure)


@pytest.mark.parametrize("profile", ["react-vite", "server-rendered-django"])
def test_installer_can_reuse_migrations_with_an_explicit_no_pull_command(profile: str) -> None:
    output = dry_run(profile, "deploy-release", "RELEASE_PULL=true", "COMPOSE=validated-compose")
    assert "pull " not in output
    assert "validated-compose" in output
    assert "python -m app.manage migrate" in output
    assert "python -m app.manage collectstatic" in output
    assert output.count(" up -d --no-build\n") == 1
    assert "--force-recreate" not in output


def test_shared_deploy_requires_an_explicit_compose_command() -> None:
    result = subprocess.run(["make", "deploy-release"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert "Set COMPOSE to the intended release Compose command" in result.stderr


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
