"""Record production startup attempts outside the checkout."""

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from release_bundle import Rejected, image_id, manifest_values, revision
from validate_prod_config import ConfigurationError, deployment_state_path


def previous_success(entries, project):
    for path in sorted(entries.glob("*.json"), reverse=True):
        entry = json.loads(path.read_text())
        if entry["compose_project"] == project:
            if entry["outcome"] == "succeeded":
                return entry
            if entry.get("deployment_started", True):
                raise Rejected(
                    "the previous deployment outcome leaves the database revision uncertain"
                )
    return None


def previous_rollback_tag(entries, project):
    for path in sorted(entries.glob("*.json"), reverse=True):
        entry = json.loads(path.read_text())
        if entry["compose_project"] == project and entry.get("rollback_tag"):
            return entry["rollback_tag"]
    return ""


def take_snapshot(make, tag, previous_tag):
    result = subprocess.run(
        [
            make,
            "-o",
            "prepare-prod",
            "backup-prod",
            "BACKUP_BUILD=true",
            "RELEASE_START_FLAGS=--pull never",
            f"BACKUP_ROLLBACK_TAG={tag}",
            f"BACKUP_PREVIOUS_ROLLBACK_TAG={previous_tag}",
        ],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
    )
    print(result.stdout, end="", flush=True)
    if result.returncode:
        raise Rejected("pre-migration backup failed")
    snapshots = re.findall(r"^BACKUP_SNAPSHOT_ID=([0-9a-f]{64})$", result.stdout, re.MULTILINE)
    if len(snapshots) != 1:
        raise Rejected("pre-migration backup did not report one snapshot ID")
    return snapshots[0]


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
        subprocess.run(
            ["docker", "image", "save", "--output", str(work / "images.tar"), *image_ids.values()],
            check=True,
        )
        (work / "image-ids.json").write_text(json.dumps(image_ids, sort_keys=True) + "\n")
        profile = values["SCAFFOLD_PROFILE"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", profile):
            raise Rejected("invalid previous release profile")
        evidence = Path(".local/checks") / profile / f"{rev}.json"
        if evidence.is_file():
            shutil.copyfile(evidence, work / "source-check.json")
        work.rename(destination)
    return str(destination.relative_to(directory))


def deploy(directory, manifest, compose_project, command, backup):
    values = manifest_values(manifest)
    now = time.time_ns()
    entry = {
        "revision": values["RELEASE_REVISION"],
        "images": {
            "backend": values["RELEASE_BACKEND_IMAGE"],
            "web": values["RELEASE_WEB_IMAGE"],
        },
        "compose_project": compose_project,
        "manifest": str(manifest.resolve()),
        "deployment_started": False,
        "outcome": "pending",
        "recorded_at": datetime.fromtimestamp(now / 1_000_000_000).astimezone().isoformat(),
    }
    entries = directory / "deployments"
    entries.mkdir(mode=0o700, exist_ok=True)
    previous = previous_success(entries, compose_project) if backup else None
    attempt = uuid4().hex
    destination = entries / f"{now}-{attempt}.json"
    write_entry(destination, entry)
    try:
        if previous and previous["revision"] != entry["revision"]:
            entry["previous"] = {"revision": previous["revision"], "images": previous["images"]}
            entry["previous"]["artifacts"] = retain_release(directory, attempt, previous, manifest)
            tag = f"rollback:{attempt}"
            entry["snapshot"] = take_snapshot(
                command[0], tag, previous_rollback_tag(entries, compose_project)
            )
            entry["rollback_tag"] = tag
        entry["deployment_started"] = True
        write_entry(destination, entry)
        result = subprocess.run(command, check=False)
    except (OSError, Rejected, subprocess.CalledProcessError):
        entry["outcome"] = "failed"
        write_entry(destination, entry)
        raise
    entry["outcome"] = "failed" if result.returncode else "succeeded"
    write_entry(destination, entry)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def write_entry(destination, entry):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(entry, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state")
    parser.add_argument("project")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--compose-project")
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--deploy", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        directory = deployment_state_path(options.state, options.project)
        if options.deploy:
            if not (options.manifest and options.compose_project):
                parser.error("--deploy requires --manifest and --compose-project")
            with (directory / "deployment.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return deploy(
                    directory,
                    options.manifest,
                    options.compose_project,
                    options.deploy,
                    options.backup,
                )
        else:
            for entry in sorted((directory / "deployments").glob("*.json")):
                print(entry.read_text().rstrip())
    except (
        ConfigurationError,
        KeyError,
        OSError,
        Rejected,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Production history: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
