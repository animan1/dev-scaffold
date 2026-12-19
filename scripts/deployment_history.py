"""Record deployment and migration attempts outside the checkout."""

import argparse
import fcntl
import json
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from backup import backup
from lifecycle_config import load_compose_settings, load_inputs
from release_bundle import Rejected, image_id, manifest_values, revision, write_json_atomic
from validate_prod_config import (
    ConfigurationError,
    ensure_deployment_state,
    validate_state_path,
    verify_deployment_state,
)


def previous_deployment(entries, project):
    for path in sorted(entries.glob("*.json"), reverse=True):
        entry = json.loads(path.read_text())
        if entry["compose_project"] == project:
            if entry["outcome"] == "succeeded" or entry.get("deployment_started", True):
                return entry
    return None


def previous_rollback_tag(entries, project):
    for path in sorted(entries.glob("*.json"), reverse=True):
        entry = json.loads(path.read_text())
        if entry["compose_project"] == project and entry.get("rollback_tag"):
            return entry["rollback_tag"]
    return ""


def latest_application_attempt(entries, project):
    for path in sorted(entries.glob("*.json"), reverse=True):
        entry = json.loads(path.read_text())
        if (
            entry["compose_project"] == project
            and entry.get("operation") != "migrate"
            and entry.get("deployment_started", True)
        ):
            return entry
    return {}


def validate_evidence(manifest, profile, entry, services):
    runtime = entry["runtime_images"]
    image_ids = dict(
        zip(("backend", "web"), (runtime[service]["id"] for service in services), strict=True)
    )
    if "backup" in entry["images"]:
        image_ids["backup"] = runtime["backup"]["id"]
    validate_release_evidence(
        manifest, profile, entry["revision"], image_ids, runtime[services[0]]["platform"]
    )


def release_checks(image_ids, platform=None):
    application_ids = {role: image_ids[role] for role in ("backend", "web")}
    image_check = {"schema": 1, "image_ids": image_ids}
    if platform:
        image_check["platform"] = platform
    return (
        ("source-check", "check", {"schema": 1, "source": "source-checks"}),
        ("image-check", "image-check", image_check),
        ("integration-check", "integration-test-ephemeral", {"image_ids": application_ids}),
        ("runtime-check", "verify-ephemeral", {"image_ids": application_ids}),
    )


def validate_release_evidence(manifest, profile, revision, image_ids, platform, *, local=True):
    identity = {"revision": revision, "profile": profile}
    for name, target, fields in release_checks(image_ids, platform):
        if not find_evidence(manifest, name, identity | fields, local=local):
            raise Rejected(f"{name} evidence missing or stale for {revision}. Run make {target}.")


def find_evidence(manifest, name, expected, *, local=True):
    revision = expected["revision"]
    paths = [
        manifest.with_suffix(f".{name}.json"),
        manifest.with_name(f"{revision}-{name}.json"),
    ]
    if local and name == "source-check":
        paths.insert(0, Path(".local/checks") / expected["profile"] / f"{revision}.json")
    return next((path for path in paths if evidence_matches(path, expected)), None)


def evidence_matches(path, expected):
    try:
        evidence = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    return isinstance(evidence, dict) and all(
        evidence.get(key) == value for key, value in expected.items()
    )


def checkout_release_records():
    files = subprocess.check_output(
        [
            "git",
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "-z",
            "--",
            ".local/checks",
            "deploy/releases",
        ],
        text=True,
    ).split("\0")
    release_file = (
        r"deploy/releases/[0-9a-f]{40}"
        r"(?:\.env|[.-](?:source|image|integration|runtime)-check\.json"
        r"|-(?:backend|web|backup)\.spdx\.json)"
    )
    source_check = r"\.local/checks/[a-z0-9][a-z0-9-]*/[0-9a-f]{40}\.json"
    return [Path(name) for name in files if re.fullmatch(f"{release_file}|{source_check}", name)]


def remove_environment(directory, command, remove_release_records):
    files = checkout_release_records() if remove_release_records else []
    subprocess.run(command, check=True)
    for path in files:
        path.unlink(missing_ok=True)
    for name in ("deployments", "releases"):
        path = directory / name
        if path.exists():
            shutil.rmtree(path)


def take_snapshot(settings, tag="", previous_tag=""):
    snapshot = backup(settings, rollback_tag=tag, previous_tag=previous_tag)
    if snapshot is None:
        raise Rejected("pre-migration backup did not report a snapshot ID")
    return snapshot


def retain_release(directory, attempt, previous, manifest):
    rev = revision(previous["revision"])
    previous_manifest = Path(previous.get("manifest", manifest.with_name(f"{rev}.env")))
    releases = directory / "releases"
    releases.mkdir(mode=0o700, exist_ok=True)
    destination = releases / attempt
    with tempfile.TemporaryDirectory(dir=releases) as temporary:
        work = Path(temporary)
        shutil.copyfile(previous_manifest, work / "release.env")
        values = manifest_values(work / "release.env")
        if values["RELEASE_REVISION"] != rev or any(
            values[f"RELEASE_{role.upper()}_IMAGE"] != reference
            for role, reference in previous["images"].items()
        ):
            raise Rejected("previous release manifest differs from deployment history")
        subprocess.run(["git", "archive", "-o", str(work / "source.tar"), rev], check=True)
        image_ids = {}
        for role, reference in previous["images"].items():
            resolved = subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{.Id}}", reference], text=True
            ).strip()
            image_ids[role] = image_id(resolved)
            if reference.startswith("sha256:") and reference != resolved:
                raise Rejected("previous release image differs from deployment history")
        runtime_images = previous.get("runtime_images", {})
        saved_ids = dict.fromkeys(
            [
                *image_ids.values(),
                *(image_id(item["id"]) for item in runtime_images.values()),
                *previous["images"].values(),
                *(item["reference"] for item in runtime_images.values()),
            ]
        )
        subprocess.run(
            ["docker", "image", "save", "--output", str(work / "images.tar"), *saved_ids],
            check=True,
        )
        (work / "image-ids.json").write_text(json.dumps(image_ids, sort_keys=True) + "\n")
        if runtime_images:
            (work / "runtime-images.json").write_text(
                json.dumps(runtime_images, sort_keys=True) + "\n"
            )
        profile = values["SCAFFOLD_PROFILE"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", profile):
            raise Rejected("invalid previous release profile")
        identity = {"revision": rev, "profile": profile}
        for name, _, fields in release_checks(image_ids):
            evidence_path = find_evidence(previous_manifest, name, identity | fields)
            if evidence_path:
                shutil.copyfile(evidence_path, work / f"{name}.json")
        work.rename(destination)
    return str(destination.relative_to(directory))


def deploy(
    directory,
    settings,
    command,
    with_backup,
    runtime_images,
    migration_only,
    services,
    database_command=None,
):
    manifest = settings.manifest
    compose_project = settings.compose_project
    now = time.time_ns()
    entry = {
        "compose_project": compose_project,
        "deployment_started": False,
        "outcome": "pending",
        "recorded_at": datetime.fromtimestamp(now / 1_000_000_000).astimezone().isoformat(),
    }
    if manifest:
        values = manifest_values(manifest)
        roles = ("backend", "web", "backup") if with_backup else ("backend", "web")
        entry.update(
            revision=values["RELEASE_REVISION"],
            images={role: values[f"RELEASE_{role.upper()}_IMAGE"] for role in roles},
            runtime_images=runtime_images,
            manifest=str(manifest.resolve()),
        )
    else:
        entry["revision"] = revision(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip())
    if migration_only:
        entry["operation"] = "migrate"
    entries = directory / "deployments"
    if services:
        last = latest_application_attempt(entries, compose_project)
        if last.get("outcome") != "succeeded" or any(
            last.get(key) != entry[key] for key in ("revision", "runtime_images")
        ):
            validate_evidence(manifest, values["SCAFFOLD_PROFILE"], entry, services)
    if not command:
        return 0
    entries.mkdir(mode=0o700, exist_ok=True)
    previous = previous_deployment(entries, compose_project) if with_backup and manifest else None
    attempt = uuid4().hex
    destination = entries / f"{now}-{attempt}.json"
    write_json_atomic(destination, entry)
    try:
        if previous and previous["outcome"] != "succeeded":
            print(
                f"Previous deployment {previous['revision']} was {previous['outcome']}. "
                "Backing up the current database before retrying.\n"
                "View deployment history with make history-<env>.\n\n"
                "Recovery guide:\n"
                "  https://github.com/animan1/dev-scaffold/blob/main/"
                "docs/makefile-workflows.md#retrying-after-an-uncertain-deployment",
                flush=True,
            )
            entry["resumed_after"] = previous["revision"]
            entry["snapshot"] = take_snapshot(settings)
        elif previous and previous["revision"] != entry["revision"]:
            entry["previous"] = {"revision": previous["revision"], "images": previous["images"]}
            entry["previous"]["artifacts"] = retain_release(directory, attempt, previous, manifest)
            tag = f"rollback:{attempt}"
            entry["snapshot"] = take_snapshot(
                settings, tag, previous_rollback_tag(entries, compose_project)
            )
            entry["rollback_tag"] = tag
        elif with_backup and migration_only:
            entry["snapshot"] = take_snapshot(settings)
        entry["deployment_started"] = True
        write_json_atomic(destination, entry)
        if database_command:
            subprocess.run(database_command, check=True)
        result = subprocess.run(command, check=False)
    except (ConfigurationError, KeyError, ValueError, OSError, Rejected, subprocess.CalledProcessError):
        entry["outcome"] = "failed"
        write_json_atomic(destination, entry)
        raise
    entry["outcome"] = "failed" if result.returncode else "succeeded"
    write_json_atomic(destination, entry)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path, nargs="?")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--common-env-file", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--compose-project")
    parser.add_argument("--runtime-images", type=json.loads)
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--migration-only", action="store_true")
    parser.add_argument("--promotion-services", nargs=2, metavar=("BACKEND", "WEB"))
    parser.add_argument("--deploy", nargs=argparse.REMAINDER)
    parser.add_argument("--remove-release-records", action="store_true")
    parser.add_argument("--remove", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        if options.remove:
            values = load_inputs(options.common_env_file, options.env_file, ("DEPLOYMENT_STATE_PATH",)) if (
                options.common_env_file and options.env_file
            ) else {}
            directory = validate_state_path(values.get("DEPLOYMENT_STATE_PATH") or options.state)
            if not directory.exists():
                ensure_deployment_state(directory)
            verify_deployment_state(directory)
            with (directory / "deployment.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                remove_environment(directory, options.remove, options.remove_release_records)
        elif options.deploy or options.promotion_services:
            if not (options.manifest and options.compose_project and options.common_env_file and options.env_file):
                parser.error("production preflight requires the manifest, Compose project and prepared configuration")
            settings = load_compose_settings(options.common_env_file, options.env_file, options.manifest)
            directory = validate_state_path(settings.state_path)
            verify_deployment_state(directory)
            if settings.compose_project != options.compose_project:
                raise Rejected("Prepared COMPOSE_PROJECT_NAME does not match the selected project. Run make prepare-<env>.")
            with (directory / "deployment.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return deploy(
                    directory,
                    settings,
                    options.deploy,
                    options.backup,
                    options.runtime_images,
                    options.migration_only,
                    options.promotion_services,
                )
        else:
            if not (options.common_env_file and options.env_file):
                parser.error("history requires the common and prepared environment files")
            settings = load_compose_settings(options.common_env_file, options.env_file)
            directory = validate_state_path(settings.state_path)
            entries = sorted((directory / "deployments").glob("*.json"))
            print(json.dumps([json.loads(entry.read_text()) for entry in entries], indent=2))
    except (
        ConfigurationError,
        KeyError,
        ValueError,
        OSError,
        Rejected,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Deployment history: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
