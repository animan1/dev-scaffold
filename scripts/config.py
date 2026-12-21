"""Write a private resolved Compose configuration for inspection."""

import argparse
import json
import subprocess
from pathlib import Path

from compose_files import compose_command
from lifecycle_config import load_compose_settings
from release_bundle import write_json_atomic


def write_config(settings, environment):
    compose = compose_command(settings)
    model = json.loads(subprocess.check_output([*compose, "config", "--format", "json"], text=True))
    output = Path(".local/config") / f"{environment}.json"
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_json_atomic(output, model)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("environment", choices=("dev", "prod", "ephemeral"))
    options = parser.parse_args()
    try:
        settings = load_compose_settings(
            options.common_env_file, options.env_file, options.manifest
        )
        print(write_config(settings, options.environment))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Configuration inspection failed: {error}\n")


if __name__ == "__main__":
    main()
