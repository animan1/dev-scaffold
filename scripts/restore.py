"""Replace a prepared environment's database from an explicit backup snapshot."""

import argparse
import re
import subprocess
from pathlib import Path

from backup import backup_runtime, disabled_backup_message, initialize_backup_storage
from down import down
from lifecycle_config import load_compose_settings
from profile_metadata import PROFILES
from release_bundle import Rejected
from up_service import up_service
from validate_prod_config import ConfigurationError


def restore(settings, snapshot):
    compose = backup_runtime(settings)
    if compose is None:
        raise ConfigurationError(disabled_backup_message(settings))
    services = subprocess.check_output(
        [*compose, "config", "--services"], text=True
    ).splitlines()
    run = initialize_backup_storage(compose)
    for writer in (PROFILES[settings.profile].application, "monitor", "backup"):
        if writer in services:
            down(settings, writer)
    up_service(settings, "db")
    subprocess.run(
        [
            *run,
            "-e",
            "BACKUP_RESTORE_CONFIRMATION=restore-production-database",
            "-e",
            f"BACKUP_RESTORE_SNAPSHOT={snapshot}",
            "backup",
            "restore",
        ],
        check=True,
    )
    print(
        "Database restore complete; run the consuming project's migration, startup, and smoke procedures."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--confirm", required=True)
    parser.add_argument("environment", choices=("dev", "prod", "ephemeral"))
    options = parser.parse_args()
    try:
        if options.confirm != f"restore-{options.environment}" or not re.fullmatch(
            r"[0-9a-f]{8,64}", options.snapshot
        ):
            raise ValueError(
                f"Run make restore-{options.environment} CONFIRM=restore-{options.environment} "
                "BACKUP_SNAPSHOT=SNAPSHOT_ID with an explicit snapshot ID."
            )
        restore(
            load_compose_settings(
                options.common_env_file, options.env_file, options.manifest
            ),
            options.snapshot,
        )
    except (
        ConfigurationError,
        KeyError,
        ValueError,
        OSError,
        Rejected,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Database restore failed: {error}\n")


if __name__ == "__main__":
    main()
