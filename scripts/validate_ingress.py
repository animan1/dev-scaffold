"""Validate host ingress in a rendered Compose model read from stdin."""

import argparse
import json
import sys
from pathlib import Path

from lifecycle_config import read_inputs, require_input
from profile_metadata import PROFILES

from validate_prod_config import ConfigurationError, validate_ingress


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("env_file", type=Path)
    options = parser.parse_args()
    try:
        settings = read_inputs(
            options.env_file, ("HOST_INGRESS", "HOST_INGRESS_HOST", "SCAFFOLD_PROFILE")
        )
        config = json.load(sys.stdin)
        if require_input(settings, "HOST_INGRESS", options.env_file) == "0":
            return
        profile = require_input(settings, "SCAFFOLD_PROFILE", options.env_file)
        application = config["services"][PROFILES[profile].application]["environment"]
        validate_ingress(
            config, application,
            public_host=require_input(settings, "HOST_INGRESS_HOST", options.env_file),
        )
    except ConfigurationError as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, TypeError, ValueError, OSError):
        parser.exit(1, "Invalid Compose configuration for host ingress\n")


if __name__ == "__main__":
    main()
