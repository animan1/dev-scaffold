"""Run the existing deployment targets, optionally restoring a published snapshot."""

import argparse
import os
import re
import subprocess
from pathlib import Path

from release_bundle import Rejected, require


RECOVERY_FILE = Path(".local/recovery.env")


def git_output(*arguments):
    return subprocess.check_output(["git", *arguments], text=True).strip()


def recovery_inputs():
    fields = dict(
        line.removeprefix("export ").split("=", 1)
        for line in RECOVERY_FILE.read_text().splitlines()
    )
    for field, length in (
        ("RELEASE_REVISION", 40),
        ("RELEASE_IDENTITY", 64),
        ("BACKUP_SNAPSHOT", 64),
    ):
        require(
            re.fullmatch(rf"[0-9a-f]{{{length}}}", fields.get(field, "")),
            f"invalid {field} in {RECOVERY_FILE}",
        )
    return fields


def deploy(options):
    target = options.environment
    environment = os.environ.copy()
    environment.pop("RELEASE_IDENTITY", None)

    def make(*arguments):
        subprocess.run([options.make, *arguments], check=True, env=environment)

    snapshot = None
    if options.recover:
        require(options.confirm == f"recover-{target}", f"set CONFIRM=recover-{target}")
        require(
            not git_output("status", "--porcelain"),
            "recovery requires a clean checkout",
        )
        make(f"snapshots-{target}", "SELECT=newest", f"ENV_FILE={RECOVERY_FILE}")
        inputs = recovery_inputs()
        snapshot = inputs["BACKUP_SNAPSHOT"]
        environment["RELEASE_IDENTITY"] = inputs["RELEASE_IDENTITY"]
        subprocess.run(
            ["git", "switch", "--detach", inputs["RELEASE_REVISION"]], check=True
        )

    revision = f"RELEASE_REVISION={git_output('rev-parse', 'HEAD')}"
    if target == "prod":
        make("download", revision)
        make("image-check", revision)
    else:
        make("setup", revision)
    if snapshot:
        make(
            f"restore-{target}",
            revision,
            "BACKUP_REPOSITORY=/publication",
            f"BACKUP_SNAPSHOT={snapshot}",
            f"CONFIRM=restore-{target}",
        )
    make(f"up-{target}", revision)
    make(f"verify-{target}", revision)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=("dev", "prod"))
    parser.add_argument("make")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--confirm", default="")
    options = parser.parse_args()
    try:
        deploy(options)
    except (OSError, ValueError, Rejected, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{options.environment} deployment failed: {error}\n")


if __name__ == "__main__":
    main()
