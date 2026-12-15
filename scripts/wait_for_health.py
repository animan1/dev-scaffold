"""Wait for the configured application health endpoint."""

import argparse
from pathlib import Path

from http_client import HttpClient
from lifecycle_config import load_verification_settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    options = parser.parse_args()
    try:
        settings = load_verification_settings(options.common, options.private)
        HttpClient.from_settings(settings).wait()
    except (ValueError, OSError) as error:
        parser.exit(1, f"Readiness check failed: {error}\n")


if __name__ == "__main__":
    main()
