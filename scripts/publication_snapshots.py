"""List snapshots in the configured host publication repository."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from release_bundle import Rejected, require


def publication_inputs(command):
    config = json.loads(subprocess.check_output(command, text=True))
    backup = config["services"]["backup"]
    environment = backup["environment"]
    mount = next(item for item in backup["volumes"] if item["target"] == "/publication")
    require(
        mount["type"] == "bind" and Path(mount["source"]).is_dir(),
        "configure BACKUP_PUBLICATION_PATH to an existing publication repository",
    )
    return (
        mount["source"],
        environment["RESTIC_PASSWORD"],
        backup["user"],
        environment["BACKUP_HOST"],
        environment["BACKUP_TAG"],
    )


def list_snapshots(image, repository, password, user, host, tag):
    require(password, "supply the original repository password")
    require(
        re.fullmatch(r"[a-zA-Z0-9_./:-]+@sha256:[0-9a-f]{64}", image),
        "use the pinned Restic image",
    )
    require("," not in repository, "backup path cannot contain a comma")
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--user",
            user,
            "--env",
            "RESTIC_PASSWORD",
            "--mount",
            f"type=bind,source={repository},target=/publication,readonly",
            "--entrypoint",
            "restic",
            image,
            "-r",
            "/publication",
            "--no-cache",
            "snapshots",
            "--no-lock",
            "--host",
            host,
            "--tag",
            tag,
            "--tag",
            f"{tag}-rollback",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "RESTIC_PASSWORD": password},
    )
    if result.stderr:
        sys.stderr.write(result.stderr)
    result.check_returncode()
    require(
        "failed to load snapshot" not in result.stderr.lower(),
        "Restic skipped unreadable snapshots. Verify the publication repository.",
    )
    print(result.stdout, end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        list_snapshots(options.image, *publication_inputs(options.command))
    except (
        OSError,
        ValueError,
        KeyError,
        StopIteration,
        Rejected,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Snapshot listing failed: {error}\n")


if __name__ == "__main__":
    main()
