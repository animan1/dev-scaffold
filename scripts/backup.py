"""Capture a database backup using the prepared runtime configuration."""

import argparse
import json
import re
import subprocess
from pathlib import Path

from compose_files import compose_command
from lifecycle_config import load_compose_settings
from profile_metadata import PROFILES
from release_bundle import Rejected, image_id, revision
from validate_prod_config import ConfigurationError, prepare_backup_paths, validate_backup_inputs


def release_tags(compose, application, source):
    container = subprocess.check_output([*compose, "ps", "-q", application], text=True).strip()
    if not container:
        # A database can still be backed up after a failed deployment. No release is known.
        return []
    image = image_id(subprocess.check_output(
        ["docker", "container", "inspect", "--format", "{{.Image}}", container], text=True
    ).strip())
    if source == "checkout":
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    else:
        inputs = json.loads(subprocess.check_output(
            ["docker", "container", "inspect", "--format", "{{json .Config.Env}}", container], text=True
        ))
        commit = next((value.removeprefix("RELEASE_REVISION=") for value in inputs
                       if value.startswith("RELEASE_REVISION=")), "")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            return []
    return ["-e", f"BACKUP_RELEASE_REVISION={revision(commit)}", "-e", f"BACKUP_BACKEND_IMAGE={image}"]


def snapshot_id(output):
    snapshots = re.findall(r"^BACKUP_SNAPSHOT_ID=([0-9a-f]{64})$", output, re.MULTILINE)
    if len(snapshots) != 1:
        raise Rejected("backup did not report one snapshot ID")
    return snapshots[0]


def backup_runtime(settings, *, compose=None):
    if compose is None:
        compose = compose_command(settings)
    config = json.loads(subprocess.check_output([*compose, "config", "--format", "json"], text=True))
    if "backup" not in config["services"]:
        return None
    validate_backup_inputs(config, interactive=False, path=settings.private)
    prepare_backup_paths(config, fix=False)
    return compose


def initialize_backup_storage(compose):
    run = [*compose, "run", "--rm", "--no-deps", "--pull", "never"]
    subprocess.run([*run, "backup-init"], check=True)
    return run


def start_backup_dependencies(compose):
    run = initialize_backup_storage(compose)
    subprocess.run([*compose, "up", "-d", "--wait", "--no-build", "--pull", "never", "db"], check=True)
    return run


def backup(settings, *, rollback_tag="", previous_tag=""):
    compose = backup_runtime(settings)
    if compose is None:
        print("Backups are disabled.")
        return None
    tags = release_tags(compose, PROFILES[settings.profile].application, settings.application_source)
    if not tags:
        print("Running release identity unavailable; capturing an untagged backup.")
    if rollback_tag:
        tags.extend(("-e", f"BACKUP_ROLLBACK_TAG={rollback_tag}",
                     "-e", f"BACKUP_PREVIOUS_ROLLBACK_TAG={previous_tag}"))
    run = start_backup_dependencies(compose)
    result = subprocess.run([*run, *tags, "backup", "once"], stdout=subprocess.PIPE, text=True, check=False)
    print(result.stdout, end="", flush=True)
    result.check_returncode()
    return snapshot_id(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    options = parser.parse_args()
    try:
        backup(load_compose_settings(options.common_env_file, options.env_file, options.manifest))
    except (ConfigurationError, ValueError, KeyError, OSError, Rejected, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Backup failed: {error}\n")


if __name__ == "__main__":
    main()
