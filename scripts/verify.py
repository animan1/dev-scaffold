"""Verify an application using explicit connection settings."""

import argparse
import re
import subprocess
from dataclasses import replace
from pathlib import Path

from http_client import HttpClient
from lifecycle_config import load_verification_settings
from profile_metadata import PROFILES
from record_runtime_check import record_running
from release_bundle import Rejected


def verify(client, homepage):
    client.wait()
    client.check("/api/healthz")
    client.check("/static/smoketest.txt")
    if not re.search(homepage, client.body("/"), re.IGNORECASE):
        raise ValueError("Homepage does not match the application profile")


def verify_ingress(client, settings):
    origin = HttpClient.from_settings(settings, raw_origin=True)
    if settings.host_ingress:
        forwarded = replace(origin, forwarded_https=True)
        checks = (
            (forwarded.headers("/admin"), r"^location: /admin/$"),
            (forwarded.headers("/admin/"), r"^location: /admin/login/"),
        )
        code = origin.status("/api/healthz")
        if code != "301":
            raise ValueError(f"Origin must require the trusted ingress scheme header (got {code})")
    else:
        direct = replace(client, follow_https=False)
        checks = (
            (origin.headers("/"), rf"^location: https://{re.escape(settings.host)}:{settings.https_port}/"),
            (direct.headers("/admin/"), r"^location: /admin/login/\?next=/admin/"),
            (direct.headers("/admin/login/"), r"^set-cookie: csrftoken=.*; secure(;|\s|$)"),
        )
    for response, pattern in checks:
        if not re.search(pattern, response.replace("\r", ""), re.IGNORECASE | re.MULTILINE):
            raise ValueError("Ingress response did not contain the expected redirect or secure cookie")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    options = parser.parse_args()
    try:
        settings = load_verification_settings(options.common, options.private)
        client = HttpClient.from_settings(settings)
        profile = PROFILES[settings.profile]
        verify(client, profile.homepage_pattern)
        if settings.route != "local-http":
            verify_ingress(client, settings)
        if settings.route == "origin":
            record_running(settings, profile, "runtime-check")
        return 0
    except (ValueError, KeyError, Rejected, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
