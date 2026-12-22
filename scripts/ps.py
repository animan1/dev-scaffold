"""Display container status for a prepared Compose project."""

import argparse
import subprocess
from pathlib import Path

from lifecycle_config import load_compose_settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("service", nargs="?")
    options = parser.parse_args()
    try:
        settings = load_compose_settings(options.common_env_file, options.env_file)
        command = ["docker", "compose", "--project-name", settings.compose_project, "ps"]
        if options.service:
            command.append(options.service)
        subprocess.run(command, check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Status failed: {error}\n")


if __name__ == "__main__":
    main()
