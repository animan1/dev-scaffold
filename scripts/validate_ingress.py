"""Validate release ingress and local TLS inputs."""

import argparse
import json
import sys
from pathlib import Path

from lifecycle_config import load_compose_settings
from profile_metadata import PROFILES

from validate_prod_config import ConfigurationError, prepare_local_tls, validate_ingress


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common_env_file", type=Path)
    parser.add_argument("env_file", type=Path)
    parser.add_argument("--tls", action="store_true", help="check standalone TLS certificates")
    options = parser.parse_args()
    try:
        settings = load_compose_settings(options.common_env_file, options.env_file)
        if options.tls:
            if not settings.host_ingress:
                prepare_local_tls(
                    settings.public_host, generate=False, fix=False,
                    directory=Path("deploy/nginx/certs"), days=365, renew_before=0,
                )
            return
        config = json.load(sys.stdin)
        if not settings.host_ingress:
            return
        application = config["services"][PROFILES[settings.profile].application]["environment"]
        validate_ingress(
            config, application,
            public_host=settings.public_host,
        )
    except ConfigurationError as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, TypeError, ValueError, OSError):
        parser.exit(1, "Invalid Compose configuration for host ingress\n")


if __name__ == "__main__":
    main()
