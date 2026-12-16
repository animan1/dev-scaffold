"""Check database writes and file delivery for the running ephemeral release."""

import argparse
import subprocess
from pathlib import Path

from http_client import HttpClient
from lifecycle_config import load_verification_settings
from profile_metadata import PROFILES
from record_runtime_check import record_running
from release_bundle import Rejected


def integration_test(settings, compose):
    if settings.route != "origin":
        raise ValueError("Integration checks require the disposable release origin")
    profile = PROFILES[settings.profile]
    service = profile.application
    client = HttpClient.from_settings(settings)
    client.wait()
    subprocess.run(
        [*compose, "exec", "-T", service, "python", "-m", "app.manage", "test_deployment"],
        check=True,
    )
    if profile.media_probe:
        subprocess.run(
            [*compose, "exec", "-T", service, "sh", "-c",
             'printf "MEDIA_OK\\n" > "$1"', "sh", profile.media_probe],
            check=True,
        )

    subprocess.run([*compose, "stop", service], check=True)
    try:
        if "STATIC_OK" not in client.body("/static/smoketest.txt"):
            raise ValueError("Static smoke test did not return STATIC_OK")
        if profile.media_probe and "MEDIA_OK" not in client.body(profile.media_probe):
            raise ValueError("Media smoke test did not return MEDIA_OK")
    finally:
        subprocess.run([*compose, "start", service], check=True)
    record_running(settings, profile, "integration-check")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--compose", nargs=argparse.REMAINDER, required=True)
    options = parser.parse_args()
    try:
        settings = load_verification_settings(options.common, options.private, manifest=options.manifest)
        integration_test(settings, options.compose)
    except (ValueError, KeyError, OSError, Rejected, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Integration check failed: {error}\n")


if __name__ == "__main__":
    main()
