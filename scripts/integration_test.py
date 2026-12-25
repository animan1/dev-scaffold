"""Check database writes in the running application and recorded-release delivery."""

import argparse
import subprocess
from pathlib import Path

from http_client import HttpClient
from lifecycle_config import load_verification_settings
from profile_metadata import PROFILES
from record_runtime_check import record_running
from release_bundle import Rejected


def verify_release_delivery(settings, profile, compose, client):
    service = profile.application
    if profile.media_probe:
        subprocess.run(
            [
                *compose,
                "exec",
                "-T",
                service,
                "sh",
                "-c",
                'printf "MEDIA_OK\\n" > "$1"',
                "sh",
                profile.media_probe,
            ],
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


def integration_test(settings):
    if settings.route not in ("local-http", "origin"):
        raise ValueError(
            "Integration checks are supported only in development and ephemeral environments."
        )
    profile = PROFILES[settings.profile]
    compose = ["docker", "compose", "--project-name", settings.project]
    client = HttpClient.from_settings(settings)
    client.wait()
    subprocess.run(
        [
            *compose,
            "exec",
            "-T",
            profile.application,
            "python",
            "-m",
            "app.manage",
            "test_deployment",
        ],
        check=True,
    )
    if settings.route == "origin":
        verify_release_delivery(settings, profile, compose, client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    options = parser.parse_args()
    try:
        settings = load_verification_settings(options.common, options.private)
        integration_test(settings)
    except (
        ValueError,
        KeyError,
        OSError,
        Rejected,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Integration check failed: {error}\n")


if __name__ == "__main__":
    main()
