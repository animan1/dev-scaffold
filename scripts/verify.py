"""Verify an application using explicit connection settings."""

import argparse
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

from http_client import HttpClient
from lifecycle_config import load_verification_settings
from record_runtime_check import record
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
        checks = (
            (client.headers("/admin"), r"^location: /admin/$"),
            (client.headers("/admin/"), r"^location: /admin/login/"),
        )
        code = origin.status("/api/healthz")
        if code != "301":
            raise ValueError(f"Origin must require the trusted ingress scheme header (got {code})")
    else:
        checks = (
            (origin.headers("/"), rf"^location: https://{re.escape(settings.host)}:{settings.https_port}/"),
            (client.headers("/admin/"), r"^location: /admin/login/\?next=/admin/"),
            (client.headers("/admin/login/"), r"^set-cookie: csrftoken=.*; secure(;|\s|$)"),
        )
    for response, pattern in checks:
        if not re.search(pattern, response.replace("\r", ""), re.IGNORECASE | re.MULTILINE):
            raise ValueError("Ingress response did not contain the expected redirect or secure cookie")


PROFILES = {
    "react-vite": (r'dev-scaffold|id="root"', "backend", "nginx"),
    "server-rendered-django": (r"<main", "app", "web"),
}


def running_containers(project, services):
    return "\n".join(
        subprocess.check_output(
            ["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
             "--filter", f"label=com.docker.compose.service={service}"],
            text=True,
        )
        for service in services
    )


def record_runtime_result(settings, profile, app, web):
    project = settings.project
    record(SimpleNamespace(
        manifest=settings.manifest, profile=profile, project=project, backend=app, web=web,
        check="runtime-check", host_ingress=str(int(settings.host_ingress)),
        containers=running_containers(project, (app, web)), require_backup=False,
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    options = parser.parse_args()
    try:
        settings = load_verification_settings(options.common, options.private)
        client = HttpClient.from_settings(settings)
        profile = settings.profile
        homepage, app, web = PROFILES[profile]
        verify(client, homepage)
        if settings.route == "origin":
            verify_ingress(client, settings)
            record_runtime_result(settings, profile, app, web)
        return 0
    except (ValueError, KeyError, Rejected, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
