"""Restore the recorded revision and database snapshot together."""

import argparse
import fcntl
import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path

from compose_files import compose_command
from lifecycle_config import load_compose_settings
from profile_metadata import APPLICATIONS
from deployment_history import restoring_snapshot
from release_bundle import Rejected, manifest_values, require, revision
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
        f"no matching recorded rollback pair; run make history-{options.environment}",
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
    directory = validate_state_path(settings.state_path)
    verify_deployment_state(directory)
    entries = directory / "deployments"
    record = recovery_point(entries, options, settings)
    previous = record["previous"]
    commit, snapshot = previous["revision"], record["snapshot"]
    settings = rollback_settings(settings, directory, previous)
    check_rollback_snapshot(settings, snapshot)
    run("git", "switch", "--detach", commit)
    release = prepare_revision(options, settings, previous)
    run(options.make, f".check-up-{env}", *release)
    with (directory / "deployment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(
            recovery_point(entries, options, settings) == record,
            "rollback history changed during preparation",
        )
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
