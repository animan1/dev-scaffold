"""Restore the recorded production release and database snapshot together."""

import argparse
import fcntl
import json
import re
import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from compose_files import compose_command
from lifecycle_config import load_compose_settings
from profile_metadata import APPLICATIONS
from release_bundle import Rejected, manifest_values, require, revision, write_json_atomic
from validate_prod_config import ConfigurationError, validate_state_path, verify_deployment_state


def attempts(entries, project):
    for path in sorted(entries.glob("*.json"), reverse=True):
        entry = json.loads(path.read_text())
        if entry["compose_project"] == project and entry.get("previous"):
            yield entry


def recovery_point(entries, options, settings):
    require(
        bool(options.revision) == bool(options.snapshot),
        "supply RELEASE_REVISION and BACKUP_SNAPSHOT together",
    )
    entries = attempts(entries, settings.compose_project)
    if options.revision:
        record = next(
            (
                entry
                for entry in entries
                if entry["previous"]["revision"] == options.revision
                and entry.get("snapshot") == options.snapshot
            ),
            None,
        )
    else:
        record = next(entries, None)
    require(
        record and record.get("snapshot"),
        "no matching recorded rollback pair; run make history-prod",
    )
    require(re.fullmatch(r"[0-9a-f]{64}", record["snapshot"]), "invalid rollback snapshot ID")
    revision(record["previous"]["revision"])
    return record


def run(*args):
    subprocess.run(args, check=True)


def check_rollback_snapshot(settings, snapshot):
    compose = compose_command(settings)
    run(
        *compose, "run", "--rm", "--no-deps", "--pull", "never", "--entrypoint", "sh",
        "-e", f"BACKUP_RESTORE_SNAPSHOT={snapshot}", "backup", "-ec",
        'restic snapshots --no-lock --json --host "$BACKUP_HOST" --tag "$BACKUP_TAG" '
        '--tag "$BACKUP_TAG-rollback" | jq -e --arg id "$BACKUP_RESTORE_SNAPSHOT" '
        "'any(.[]; .id == $id)' >/dev/null",
    )


def rollback(options):
    require(options.confirm == "rollback-prod", "run make rollback-prod CONFIRM=rollback-prod")
    require(
        not subprocess.check_output(["git", "status", "--porcelain=v1"], text=True).strip(),
        "commit changes before rollback",
    )
    settings = load_compose_settings(options.common_env_file, options.env_file)
    directory = validate_state_path(settings.state_path)
    verify_deployment_state(directory)
    entries = directory / "deployments"
    record = recovery_point(entries, options, settings)
    previous = record["previous"]
    commit, snapshot = previous["revision"], record["snapshot"]
    artifacts = previous.get("artifacts", "")
    require(re.fullmatch(r"releases/[0-9a-f]{32}", artifacts), "invalid retained release path")
    retained_manifest = directory / artifacts / "release.env"
    retained = manifest_values(retained_manifest)
    profile = retained.get("SCAFFOLD_PROFILE")
    require(profile in APPLICATIONS, "invalid retained release profile")
    release = (f"RELEASE_REVISION={commit}", f"SCAFFOLD_PROFILE={profile}")
    snapshot_arg = f"BACKUP_SNAPSHOT={snapshot}"
    check_rollback_snapshot(replace(settings, manifest=retained_manifest, profile=profile), snapshot)
    run("git", "switch", "--detach", commit)
    manifest = f"deploy/releases/{commit}.env"
    release = (*release, f"RELEASE_FILE={manifest}")
    run(options.make, "download", *release)
    values = manifest_values(Path(manifest))
    require(
        all(
            values.get(f"RELEASE_{role.upper()}_IMAGE") == reference
            for role, reference in previous["images"].items()
        ),
        "downloaded images differ from the recorded rollback release",
    )
    run(options.make, "image-check", *release)
    run(options.make, ".check-up-prod", *release)
    with (directory / "deployment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(
            recovery_point(entries, options, settings) == record,
            "rollback history changed during preparation",
        )
        marker = entries / f"{time.time_ns()}-rollback.json"
        restore = {
            "revision": commit,
            "compose_project": settings.compose_project,
            "snapshot": snapshot,
            "operation": "rollback",
            "outcome": "pending",
            "deployment_started": True,
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        write_json_atomic(marker, restore)
        run(
            options.make,
            "restore-prod",
            *release,
            snapshot_arg,
            "CONFIRM=restore-prod",
            "BACKUP_BUILD=true",
            "RELEASE_START_FLAGS=--pull never",
        )
        write_json_atomic(marker, {**restore, "outcome": "restored"})
    run(options.make, "up-prod", *release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("make")
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    for name in ("confirm", "revision", "snapshot"):
        parser.add_argument("--" + name)
    try:
        rollback(parser.parse_args())
    except (
        ConfigurationError,
        KeyError,
        OSError,
        Rejected,
        ValueError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Production rollback: {error}\n")


if __name__ == "__main__":
    main()
