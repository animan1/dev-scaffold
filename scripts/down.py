"""Stop a prepared Compose project while preserving its data."""

import argparse
import subprocess
from pathlib import Path

from lifecycle_config import load_compose_project


def down(common, private):
    project = load_compose_project(common, private)
    subprocess.run(["docker", "compose", "--project-name", project, "down", "--remove-orphans"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    options = parser.parse_args()
    try:
        down(options.common_env_file, options.env_file)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Teardown failed: {error}\n")


if __name__ == "__main__":
    main()
