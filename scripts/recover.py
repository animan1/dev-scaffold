"""Recover a prepared environment from its newest database snapshot."""

import argparse
import fcntl
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from deployment_history import restoring_snapshot
from download_release import checkout_revision, output
from lifecycle_config import load_compose_settings, read_inputs
from release_bundle import Rejected, require, revision
from validate_prod_config import ConfigurationError, validate_state_path, verify_deployment_state


def recover(options):
    env = options.environment
    require(options.confirm == f"recover-{env}", f"Run make recover-{env} CONFIRM=recover-{env}")
    require(not output("git", "status", "--porcelain=v1"), "Commit changes before recovery.")
    settings = load_compose_settings(options.common_env_file, options.env_file)
    settings.require_local_database()

    def run(target, *args):
        subprocess.run([options.make, target, *args], check=True)

    with TemporaryDirectory() as directory:
        selection = Path(directory) / "recovery.env"
        run(f"snapshots-{env}", "SELECT=newest", f"ENV_FILE={selection}")
        values = read_inputs(selection)
    commit = revision(values["RELEASE_REVISION"])
    snapshot = values["BACKUP_SNAPSHOT"]
    require(re.fullmatch(r"[0-9a-f]{64}", snapshot), "Invalid recovery snapshot ID.")
    print(f"Recovering snapshot {snapshot} at revision {commit}", flush=True)
    checkout_revision(commit)
    release = (f"RELEASE_REVISION={commit}", f"RELEASE_FILE=deploy/releases/{commit}.env")
    if settings.application_source == "release":
        run("download", *release, f"PROD_ENV_FILE={options.env_file}")
        run("image-check", *release)
    else:
        run("setup")
    run(f".check-up-{env}", *release)
    directory = validate_state_path(settings.state_path)
    verify_deployment_state(directory)
    with (directory / "deployment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with restoring_snapshot(directory / "deployments", settings.compose_project, commit, snapshot):
            run(f"restore-{env}", *release, f"BACKUP_SNAPSHOT={snapshot}", f"CONFIRM=restore-{env}")
    run(f"up-{env}", *release)
    run(f"verify-{env}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("make")
    parser.add_argument("environment", choices=("dev", "prod", "ephemeral"))
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--confirm", required=True)
    try:
        recover(parser.parse_args())
    except (ConfigurationError, KeyError, OSError, Rejected, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Recovery failed: {error}\n")


if __name__ == "__main__":
    main()
