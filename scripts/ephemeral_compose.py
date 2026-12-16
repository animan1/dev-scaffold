"""Run Compose with the file list recorded during ephemeral preparation."""

import argparse
import os
from pathlib import Path

from lifecycle_config import read_inputs, require_input


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("env_file", type=Path)
    parser.add_argument("compose_args", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        settings = read_inputs(options.env_file, ("COMPOSE_FILE",))
        files = require_input(settings, "COMPOSE_FILE", options.env_file).split(os.pathsep)
        command = ["docker", "compose"]
        for file in files:
            command.extend(("-f", file))
        command.extend(("--env-file", str(options.env_file), *options.compose_args))
        os.execvp(command[0], command)
    except (ValueError, OSError) as error:
        parser.exit(1, f"Ephemeral Compose configuration failed: {error}\n")


if __name__ == "__main__":
    main()
