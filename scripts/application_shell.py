"""Run an interactive command in the running application container."""

import argparse
import subprocess
from pathlib import Path

from lifecycle_config import load_compose_settings
from profile_metadata import PROFILES


COMMANDS = {
    "shell": ("bash",),
    "console": ("python", "-m", "app.manage", "shell"),
    "superuser": ("python", "-m", "app.manage", "createsuperuser"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("command", choices=COMMANDS)
    options = parser.parse_args()
    try:
        settings = load_compose_settings(options.common_env_file, options.env_file)
        application = PROFILES[settings.profile].application
        subprocess.run(
            ["docker", "compose", "--project-name", settings.compose_project, "exec", application, *COMMANDS[options.command]],
            check=True,
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Application command failed: {error}\n")


if __name__ == "__main__":
    main()
