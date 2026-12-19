"""Stop a prepared Compose project while preserving its data."""

import argparse
import re
import subprocess
from pathlib import Path

from lifecycle_config import load_inputs, require_input


def down(common, private, other_env_files):
    if not private.is_file():
        raise ValueError(f"Missing environment settings: {private}. Run make prepare-<env> first.")
    values = load_inputs(common, private, ("COMPOSE_PROJECT_NAME",))
    project = require_input(values, "COMPOSE_PROJECT_NAME", common, private)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ValueError("Invalid COMPOSE_PROJECT_NAME. Run make prepare-<env>.")
    for other in other_env_files:
        other_project = load_inputs(common, other, ("COMPOSE_PROJECT_NAME",)).get("COMPOSE_PROJECT_NAME")
        if other_project == project:
            raise ValueError(f"The Compose project must be distinct from {other}.")
    subprocess.run(["docker", "compose", "--project-name", project, "down", "--remove-orphans"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--other-env-files", type=Path, nargs=2, required=True)
    options = parser.parse_args()
    try:
        down(options.common_env_file, options.env_file, options.other_env_files)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Teardown failed: {error}\n")


if __name__ == "__main__":
    main()
