"""Follow recent logs from a prepared Compose project."""

import argparse
import subprocess
from pathlib import Path

from lifecycle_config import load_compose_settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    options = parser.parse_args()
    try:
        settings = load_compose_settings(options.common_env_file, options.env_file)
        subprocess.run(
            ["docker", "compose", "--project-name", settings.compose_project, "logs", "-f", "--tail=200"], check=True
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Logs failed: {error}\n")


if __name__ == "__main__":
    main()
