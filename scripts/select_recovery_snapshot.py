"""Read the newest compatible snapshot from recovered backup storage."""

import argparse
import json
import subprocess
from pathlib import Path

from release_bundle import Rejected, require
from snapshot_selection import repository_snapshots, select


def publication_inputs(command):
    config = json.loads(subprocess.check_output(command, text=True))
    backup = config["services"]["backup"]
    environment = backup["environment"]
    mount = next(item for item in backup["volumes"] if item["target"] == "/publication")
    require(
        mount["type"] == "bind" and Path(mount["source"]).is_dir(),
        "configure BACKUP_PUBLICATION_PATH to the recovered repository",
    )
    return (
        mount["source"],
        environment["RESTIC_PASSWORD"],
        backup["user"],
        environment["BACKUP_HOST"],
        environment["BACKUP_TAG"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("image")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        select(
            options.output,
            lambda: repository_snapshots(options.image, *publication_inputs(options.command)),
        )
    except (
        OSError,
        ValueError,
        KeyError,
        StopIteration,
        Rejected,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Snapshot selection failed: {error}\n")


if __name__ == "__main__":
    main()
