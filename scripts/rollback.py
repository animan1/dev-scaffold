"""Restore the recorded revision and database snapshot together."""

import argparse
import fcntl
import json
import re
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from compose_files import compose_command
from lifecycle_config import load_compose_settings
from profile_metadata import APPLICATIONS
from deployment_history import restoring_snapshot
from release_bundle import Rejected, manifest_values, require, revision
from snapshots import repository_snapshots, snapshot_revision
from validate_prod_config import ConfigurationError, validate_state_path, verify_deployment_state


def attempts(entries, project):
    for path in sorted(entries.glob("*.json"), reverse=True):
        entry = json.loads(path.read_text())
        if entry["compose_project"] == project and entry.get("previous"):
            yield entry


def recovery_point(entries, options, settings, snapshots):
    for entry in attempts(entries, settings.compose_project):
        commit = entry["previous"]["revision"]
        snapshot = entry.get("snapshot")
        if options.revision and (commit, snapshot) != (options.revision, options.snapshot):
            continue
        if snapshot not in snapshots:
            continue
        try:
            captured = snapshot_revision(snapshots[snapshot])
        except ValueError:
            continue
        if captured == commit:
            return entry
    raise Rejected(f"no retained verified rollback pair; run make history-{options.environment}")


def run(*args):
    subprocess.run(args, check=True)


def snapshot_inventory(settings):
    records = repository_snapshots(compose_command(settings))
    return {record["id"]: record for record in records}


def review_snapshots(record, snapshots, options):
    env = options.environment
    commit = revision(record["previous"]["revision"])
    snapshot = record["snapshot"]
    require(re.fullmatch(r"[0-9a-f]{64}", snapshot), "invalid rollback snapshot ID")
    selected = datetime.fromisoformat(snapshots[snapshot]["time"]).astimezone(UTC)
    now = datetime.now(UTC)

    def describe(identifier, captured):
        age = max(0, int((now - captured).total_seconds()))
        return f"{identifier}  {captured.isoformat()}  ({age // 3600}h {age % 3600 // 60}m ago)"

    print(f"Rollback revision {commit}, snapshot {describe(snapshot, selected)}", flush=True)
    newer = []
    for identifier, item in snapshots.items():
        captured = datetime.fromisoformat(item["time"]).astimezone(UTC)
        if captured <= selected:
            continue
        try:
            snapshot_revision(item)
        except ValueError:
            newer.append((captured, identifier))
    if not newer:
        return
    print("Newer snapshots with unknown release identity:", flush=True)
    for captured, identifier in sorted(newer):
        print(f"  {describe(identifier, captured)}", flush=True)
    print(f"Restoring discards writes after {selected.isoformat()}.", flush=True)
    if not options.snapshot:
        raise Rejected(
            f"Review with make snapshots-{env}. To use the verified pair, run "
            f"make rollback-{env} CONFIRM=rollback-{env} RELEASE_REVISION={commit} BACKUP_SNAPSHOT={snapshot}. "
            f"For a manual database replacement, run make restore-{env} "
            f"CONFIRM=restore-{env} BACKUP_SNAPSHOT=<selected-id>."
        )


def rollback_settings(settings, directory, previous):
    if settings.application_source == "checkout":
        return settings
    artifacts = previous.get("artifacts", "")
    require(re.fullmatch(r"releases/[0-9a-f]{32}", artifacts), "invalid retained release path")
    retained_manifest = directory / artifacts / "release.env"
    retained = manifest_values(retained_manifest)
    profile = retained.get("SCAFFOLD_PROFILE")
    require(profile in APPLICATIONS, "invalid retained release profile")
    return replace(settings, manifest=retained_manifest, profile=profile)


def prepare_revision(options, settings, previous):
    commit = previous["revision"]
    if settings.manifest is None:
        run(options.make, "setup")
        return (f"RELEASE_REVISION={commit}",)
    manifest = f"deploy/releases/{commit}.env"
    release = (f"RELEASE_REVISION={commit}", f"SCAFFOLD_PROFILE={settings.profile}", f"RELEASE_FILE={manifest}")
    run(options.make, "download", *release, f"PROD_ENV_FILE={options.env_file}")
    values = manifest_values(Path(manifest))
    require(
        all(
            values.get(f"RELEASE_{role.upper()}_IMAGE") == reference
            for role, reference in previous["images"].items()
        ),
        "downloaded images differ from the recorded rollback release",
    )
    run(options.make, "image-check", *release)
    return release


def rollback(options):
    env = options.environment
    require(options.confirm == f"rollback-{env}", f"run make rollback-{env} CONFIRM=rollback-{env}")
    require(
        not subprocess.check_output(["git", "status", "--porcelain=v1"], text=True).strip(),
        "commit changes before rollback",
    )
    settings = load_compose_settings(options.common_env_file, options.env_file)
    settings.require_local_database()
    directory = validate_state_path(settings.state_path)
    verify_deployment_state(directory)
    entries = directory / "deployments"
    require(
        bool(options.revision) == bool(options.snapshot),
        "supply RELEASE_REVISION and BACKUP_SNAPSHOT together",
    )
    latest = next(attempts(entries, settings.compose_project), None)
    require(latest, f"no recorded rollback pair; run make history-{env}")
    repository = rollback_settings(settings, directory, latest["previous"])
    snapshots = snapshot_inventory(repository)
    record = recovery_point(entries, options, settings, snapshots)
    review_snapshots(record, snapshots, options)
    previous = record["previous"]
    commit, snapshot = previous["revision"], record["snapshot"]
    settings = rollback_settings(settings, directory, previous)
    run("git", "switch", "--detach", commit)
    release = prepare_revision(options, settings, previous)
    run(options.make, f".check-up-{env}", *release)
    with (directory / "deployment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = snapshot_inventory(repository)
        require(
            recovery_point(entries, options, settings, current) == record,
            "rollback history changed during preparation",
        )
        if current.keys() - snapshots.keys():
            review_snapshots(record, current, options)
        with restoring_snapshot(entries, settings.compose_project, commit, snapshot):
            run(
                options.make,
                f"restore-{env}",
                *release,
                f"BACKUP_SNAPSHOT={snapshot}",
                f"CONFIRM=restore-{env}",
                "BACKUP_BUILD=true",
                "RELEASE_START_FLAGS=--pull never",
            )
    run(options.make, f"up-{env}", *release)
    run(options.make, f"verify-{env}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("make")
    parser.add_argument("environment", choices=("dev", "prod", "ephemeral"))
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
        parser.exit(1, f"Rollback failed: {error}\n")


if __name__ == "__main__":
    main()
