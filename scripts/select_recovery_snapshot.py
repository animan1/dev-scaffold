"""List published snapshots or write recovery inputs for the newest one."""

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
        "configure BACKUP_PUBLICATION_PATH to an existing publication repository",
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output")
    mode.add_argument("--list", action="store_true")
    parser.add_argument("image")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        def snapshots():
            return repository_snapshots(options.image, *publication_inputs(options.command))

        if options.list:
            print(json.dumps(snapshots(), indent=2))
        else:
            select(options.output, snapshots)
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
