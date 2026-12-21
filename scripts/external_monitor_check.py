"""Run one check through the explicit external monitoring adapter."""

import argparse
import subprocess
from pathlib import Path

from compose_files import compose_command
from lifecycle_config import load_compose_settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    options = parser.parse_args()
    try:
        settings = load_compose_settings(
            options.common_env_file, options.env_file, options.manifest
        )
        compose = compose_command(settings, external_monitoring=True)
        subprocess.run(
            [
                *compose,
                "run",
                "--rm",
                "--no-deps",
                "--pull",
                "never",
                "monitor",
                "python",
                "-m",
                "app.manage",
                "monitor_operational_integrity",
            ],
            check=True,
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"External monitoring check failed: {error}\n")


if __name__ == "__main__":
    main()
