"""Verify a backup by restoring it into an isolated temporary database."""

import argparse
import subprocess
from pathlib import Path

from backup import backup_runtime, disabled_backup_message, start_backup_worker, worker_command
from lifecycle_config import load_compose_settings
from validate_prod_config import ConfigurationError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    options = parser.parse_args()
    try:
        settings = load_compose_settings(
            options.common_env_file, options.env_file, options.manifest
        )
        compose = backup_runtime(settings)
        if compose is None:
            raise ConfigurationError(disabled_backup_message(settings))
        start_backup_worker(compose)
        subprocess.run([*worker_command(compose), "verify"], check=True)
    except (
        ConfigurationError,
        ValueError,
        KeyError,
        OSError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Backup test failed: {error}\n")


if __name__ == "__main__":
    main()
