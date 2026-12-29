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


def running_release(compose, settings):
    application = PROFILES[settings.profile].application
    containers = subprocess.check_output([*compose, "ps", "-q", application], text=True).split()
    if len(containers) != 1:
        raise Rejected(f"Backup requires exactly one running {application} container.")
    container = containers[0]
    image = image_id(subprocess.check_output(
        ["docker", "container", "inspect", "--format", "{{.Image}}", container], text=True
    ).strip())
    if settings.application_source == "checkout":
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    else:
        inputs = json.loads(subprocess.check_output(
            ["docker", "container", "inspect", "--format", "{{json .Config.Env}}", container], text=True
        ))
        commit = next((value.removeprefix("RELEASE_REVISION=") for value in inputs
                       if value.startswith("RELEASE_REVISION=")), "")
    return revision(commit), image


def release_tags(commit, image):
    return ["-e", f"BACKUP_RELEASE_REVISION={commit}", "-e", f"BACKUP_BACKEND_IMAGE={image}"]


def worker_command(compose, *environment):
    return [*compose, "exec", "-T", *environment, "backup", "scaffold-backup"]


def pause_scheduled_capture(compose):
    subprocess.run([*worker_command(compose), "pause"], check=True)


def publish_running_release(compose, settings, entry):
    commit, image = running_release(compose, settings)
    arguments = ["record-release"]
    if settings.manifest:
        application = PROFILES[settings.profile].application
        if commit != entry["revision"] or image != entry["runtime_images"][application]["id"]:
            raise Rejected("Running application does not match the migrated release.")
    else:
        common, private = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--git-dir"],
            text=True,
        ).splitlines()
        arguments.append(str(Path("/git") / Path(private).relative_to(common)))
    subprocess.run([*worker_command(compose, *release_tags(commit, image)), *arguments], check=True)


def snapshot_id(output):
    snapshots = re.findall(r"^BACKUP_SNAPSHOT_ID=([0-9a-f]{64})$", output, re.MULTILINE)
    if len(snapshots) != 1:
        raise Rejected("backup did not report one snapshot ID")
    return snapshots[0]


def disabled_backup_message(settings):
    steps = ["Backups are disabled."]
    if settings.backup_profile == "none":
        steps.append(f"Set SCAFFOLD_BACKUP_PROFILE=immutable-backup in {settings.common}.")
    if settings.application_source == "checkout":
        steps.append(
            f"Set DEV_COMPOSE_PROFILES=--profile backup and a private BACKUP_PASSWORD in {settings.private}. "
            "Choose a BACKUP_PUBLICATION_PATH separate from production. "
            "Run make prepare-dev, make setup, then make up-dev."
        )
    return " ".join(steps)


def backup_runtime(settings, *, compose=None):
    settings.require_local_database()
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


def start_backup_worker(compose):
    # Compose waits for db health and successful backup-init before starting the worker.
    subprocess.run([*compose, "up", "-d", "--wait", "--no-build", "--pull", "never", "backup"], check=True)


def backup(settings, *, rollback_tag="", previous_tag="", previous_revision=None):
    compose = backup_runtime(settings)
    if compose is None:
        print(disabled_backup_message(settings))
        return None
    if previous_revision is None:
        try:
            tags = release_tags(*running_release(compose, settings))
        except (Rejected, ValueError, subprocess.CalledProcessError) as error:
            print(f"Capturing with unknown release: {error}", flush=True)
            tags = []
    else:
        # The worker checks the recorded release under its capture lock, even with writers stopped.
        tags = ["-e", f"BACKUP_RELEASE_REVISION={previous_revision}"]
    if rollback_tag:
        tags.extend(("-e", f"BACKUP_ROLLBACK_TAG={rollback_tag}",
                     "-e", f"BACKUP_PREVIOUS_ROLLBACK_TAG={previous_tag}"))
    start_backup_worker(compose)
    result = subprocess.run(
        [*worker_command(compose, *tags), "once"], stdout=subprocess.PIPE, text=True, check=False
    )
    print(result.stdout, end="", flush=True)
    result.check_returncode()
    snapshot = snapshot_id(result.stdout)
    if previous_revision is None:
        return snapshot
    captured = re.findall(r"^BACKUP_SNAPSHOT_REVISION=(.+)$", result.stdout, re.MULTILINE)
    if len(captured) != 1 or captured[0] not in ("unknown", previous_revision):
        raise Rejected("backup did not confirm the captured database revision")
    return snapshot, captured[0]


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
