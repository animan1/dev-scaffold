"""Run one operational monitoring pass in the prepared application runtime."""

import argparse
import subprocess
from pathlib import Path

from compose_files import compose_command
from lifecycle_config import load_compose_settings
from migrate import application_command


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
        command = application_command(
            compose_command(settings), settings, "monitor_operational_integrity"
        )
        subprocess.run(command, check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Monitoring check failed: {error}\n")


if __name__ == "__main__":
    main()
