"""Prevent an environment from using another environment's Compose project."""

import argparse
from pathlib import Path

from lifecycle_config import read_inputs


ENVIRONMENTS = ("prod", "dev", "ephemeral")


def compose_project(env_file, default):
    if env_file and Path(env_file).exists():
        prepared = read_inputs(Path(env_file), ("COMPOSE_PROJECT_NAME",))
        return prepared.get("COMPOSE_PROJECT_NAME") or default
    return default


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "environment", choices=tuple(name.upper() for name in ENVIRONMENTS)
    )
    for name in ENVIRONMENTS:
        parser.add_argument(
            f"--{name}", nargs=2, required=True, metavar=("ENV_FILE", "DEFAULT_PROJECT")
        )
    options = parser.parse_args()
    try:
        projects = {
            name: compose_project(*getattr(options, name)) for name in ENVIRONMENTS
        }
        selected = options.environment.lower()
        project = projects[selected]
        if not project:
            raise ValueError("Select a Compose project to check.")
        others = [name for name in ENVIRONMENTS if name != selected]
        if any(project == projects[name] for name in others):
            raise ValueError(
                f"The Compose project must be distinct from both {others[0]} and {others[1]}."
            )
    except (OSError, ValueError) as error:
        parser.exit(1, f"Project check failed: {error}\n")


if __name__ == "__main__":
    main()
