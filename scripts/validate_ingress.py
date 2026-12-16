"""Validate host ingress in a rendered Compose model read from stdin."""

import argparse
import json
import sys
from pathlib import Path

from lifecycle_config import host_ingress_settings
from profile_metadata import PROFILES

from validate_prod_config import ConfigurationError, validate_ingress


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("env_file", type=Path)
    options = parser.parse_args()
    try:
        config = json.load(sys.stdin)
        settings = host_ingress_settings(options.env_file)
        if settings is None:
            return
        profile, host = settings
        application = config["services"][PROFILES[profile].application]["environment"]
        validate_ingress(
            config, application,
            public_host=host,
        )
    except ConfigurationError as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, TypeError, ValueError, OSError):
        parser.exit(1, "Invalid Compose configuration for host ingress\n")


if __name__ == "__main__":
    main()
