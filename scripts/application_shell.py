"""Run an interactive command in a running service container."""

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
    parser.add_argument("service", nargs="?")
    options = parser.parse_args()
    if options.service and options.command != "shell":
        parser.error("A service selector is only supported for the shell command.")
    try:
        settings = load_compose_settings(options.common_env_file, options.env_file)
        application = PROFILES[settings.profile].application
        service = options.service or application
        # The application images provide Bash; other services may only provide a POSIX shell.
        command = ("sh",) if service != application else COMMANDS[options.command]
        subprocess.run(
            ["docker", "compose", "--project-name", settings.compose_project, "exec", service, *command],
            check=True,
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Application command failed: {error}\n")


if __name__ == "__main__":
    main()
