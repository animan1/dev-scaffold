"""Stop a prepared Compose project while preserving its data."""

import argparse
import subprocess
from pathlib import Path

from lifecycle_config import load_compose_settings


def down(settings, service=None):
    command = ["stop", service] if service else ["down", "--remove-orphans"]
    subprocess.run(["docker", "compose", "--project-name", settings.compose_project, *command], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("service", nargs="?")
    options = parser.parse_args()
    try:
        down(load_compose_settings(options.common_env_file, options.env_file), options.service)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Teardown failed: {error}\n")


if __name__ == "__main__":
    main()
