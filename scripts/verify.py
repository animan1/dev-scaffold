"""Verify an application using explicit connection settings."""

import argparse
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from lifecycle_config import load_verification_settings
from record_runtime_check import record
from release_bundle import Rejected


def verify(url, curl, homepage):
    health = f"{url}/api/healthz"
    print(f"Waiting for backend on {health} ...", flush=True)
    for attempt in range(60):
        if subprocess.run([*curl, health], stdout=subprocess.DEVNULL).returncode == 0:
            break
        if attempt < 59:
            time.sleep(1)
    else:
        print("Backend did not become ready in time", flush=True)
        return 1
    print("Backend is up", flush=True)
    for endpoint in (health, f"{url}/static/smoketest.txt"):
        subprocess.run([*curl, endpoint], stdout=subprocess.DEVNULL, check=True)
    body = subprocess.check_output([*curl, f"{url}/"], text=True)
    if not re.search(homepage, body, re.IGNORECASE):
        raise ValueError("Homepage does not match the application profile")
    return 0


def endpoint(settings):
    curl = ["curl", "-fsS"]
    if settings.route == "local-http":
        curl += ["-H", f"Host: {settings.host}"]
        return f"http://127.0.0.1:{settings.http_port}", curl, None

    if settings.route == "public-https":
        curl += ["--proto", "=https", "--proto-redir", "=https", "-L"]
        cert = settings.ca
        if settings.host_ingress:
            url = f"https://{settings.host}"
        else:
            url = f"https://127.0.0.1:{settings.https_port}"
            cert = cert or "deploy/nginx/certs/server.crt"
        if cert:
            curl += ["--cacert", cert]
        return url, curl, None

    http = f"http://127.0.0.1:{settings.http_port}"
    curl += ["-H", f"Host: {settings.host}"]
    ingress = (settings.host_ingress, settings.host, http, settings.https_port)
    if settings.host_ingress:
        return http, [*curl, "-H", "X-Forwarded-Proto: https"], ingress

    return f"https://127.0.0.1:{settings.https_port}", [*curl, "--cacert", settings.ca], ingress


def verify_ingress(url, curl, ingress):
    mode, host, http, https_port = ingress
    origin_curl = ["curl", "-sS", "-H", f"Host: {host}"]

    def headers(command, endpoint):
        return subprocess.check_output([*command, "-D", "-", "-o", "/dev/null", endpoint], text=True)

    if mode:
        checks = (
            (headers(curl, f"{url}/admin"), r"^location: /admin/$"),
            (headers(curl, f"{url}/admin/"), r"^location: /admin/login/"),
        )
        code = subprocess.check_output(
            [*origin_curl, "-o", "/dev/null", "-w", "%{http_code}", f"{url}/api/healthz"],
            text=True,
        )
        if code != "301":
            raise ValueError(f"Origin must require the trusted ingress scheme header (got {code})")
    else:
        checks = (
            (headers(origin_curl, f"{http}/"), rf"^location: https://{re.escape(host)}:{https_port}/"),
            (headers(curl, f"{url}/admin/"), r"^location: /admin/login/\?next=/admin/"),
            (headers(curl, f"{url}/admin/login/"), r"^set-cookie: csrftoken=.*; secure(;|\s|$)"),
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    options = parser.parse_args()
    try:
        settings = load_verification_settings(options.common, options.private)
        url, curl, ingress = endpoint(settings)
        homepage, app, web = PROFILES[settings.profile]
        status = verify(url, curl, homepage)
        if status != 0:
            return status
        if ingress:
            verify_ingress(url, curl, ingress)
            record(SimpleNamespace(
                manifest=settings.manifest, profile=settings.profile, project=settings.project, backend=app, web=web,
                check="runtime-check", host_ingress=str(int(settings.host_ingress)),
                containers=running_containers(settings.project, (app, web)), require_backup=False,
            ))
        return 0
    except (ValueError, KeyError, Rejected, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
