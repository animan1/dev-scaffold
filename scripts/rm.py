"""Remove environment resources according to the cleanup contract."""

import argparse
import os
import subprocess
from pathlib import Path

from deployment_history import remove_prepared_environment
from down import down
from lifecycle_config import load_compose_settings
from release_bundle import Rejected
from validate_prod_config import ConfigurationError


ITEMS = (
    "containers",
    "volumes",
    "env",
    "sqlite",
    "legacy-backups",
    "caches",
    "deployment-state",
    "release-records",
)
SUGGESTED_ITEMS = {
    "dev": " ".join(ITEMS),
    "prod": "containers deployment-state release-records env",
    "ephemeral": "containers volumes deployment-state",
}
COMMAND_CONTRACT = "https://github.com/animan1/dev-scaffold/blob/main/docs/makefile-design.md#command-results"


def cleanup_selections(environment, confirm):
    selections = set(confirm.split())
    if not selections or selections.difference(ITEMS):
        raise ValueError(
            f'Run make rm-{environment} CONFIRM="{SUGGESTED_ITEMS[environment]}" or list only the items to remove.\n'
            f"See {COMMAND_CONTRACT} for the full list."
        )
    if "volumes" in selections and "containers" not in selections:
        raise ValueError("Include containers in CONFIRM when removing volumes.")
    return selections


def cleanup(settings, selections, environment):
    if selections.intersection({"volumes", "deployment-state", "release-records"}):
        remove_prepared_environment(settings, selections)
    elif "containers" in selections:
        down(settings)
    if "caches" in selections and settings.profile == "react-vite":
        command = [
            "rm",
            "-rf",
            "--",
            str(Path("frontend/node_modules").absolute()),
            str(Path("frontend/coverage").absolute()),
        ]
        if subprocess.run(command, check=False).returncode:
            subprocess.run(["sudo", "--", *command], check=True)
    if "sqlite" in selections:
        for suffix in ("", "-journal", "-wal", "-shm"):
            Path(f"backend/src/app/db.sqlite3{suffix}").unlink(missing_ok=True)
    if "legacy-backups" in selections and not Path(".local").is_symlink():
        subprocess.run(
            [
                "rm",
                "-rf",
                "--",
                f".local/backups-{environment}",
                f".local/backups-{environment}.password",
                f".local/recovery-{environment}.env",
            ],
            check=True,
        )
    default_env = Path(
        ".tmp/ephemeral.env"
        if environment == "ephemeral"
        else f"deploy/.env.{environment}"
    )
    if (
        "env" in selections
        and settings.private is not None
        and os.path.abspath(settings.private) == os.path.abspath(default_env)
    ):
        default_env.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--confirm", required=True)
    parser.add_argument("environment", choices=("dev", "prod", "ephemeral"))
    options = parser.parse_args()
    try:
        selections = cleanup_selections(options.environment, options.confirm)
        private = Path(options.env_file) if options.env_file else None
        if options.environment == "ephemeral" and (
            private is None or not private.is_file()
        ):
            selections.difference_update({"containers", "volumes", "deployment-state"})
            if not selections:
                return
        cleanup(
            load_compose_settings(options.common_env_file, private),
            selections,
            options.environment,
        )
    except (
        ConfigurationError,
        KeyError,
        OSError,
        Rejected,
        ValueError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Environment cleanup failed: {error}\n")


if __name__ == "__main__":
    main()
