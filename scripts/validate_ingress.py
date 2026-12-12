"""Validate host ingress in a rendered Compose model read from stdin."""

import argparse
import json
import sys

from validate_prod_config import ConfigurationError, validate_ingress


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application_service")
    parser.add_argument("public_host")
    options = parser.parse_args()
    try:
        config = json.load(sys.stdin)
        application = config["services"][options.application_service]["environment"]
        validate_ingress(config, application, public_host=options.public_host)
    except ConfigurationError as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, TypeError, ValueError):
        parser.exit(1, "Invalid Compose configuration for host ingress\n")


if __name__ == "__main__":
    main()
