"""Verify an application using explicit connection settings."""

import argparse
import json
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from lifecycle_config import load_inputs, require_input, require_port
from record_runtime_check import record
from release_bundle import Rejected
from validate_prod_config import ConfigurationError, validate_ingress


INPUT_KEYS = (
    "APP_HOST", "DEV_HTTP_PORT", "HOST_INGRESS", "HOST_INGRESS_HOST",
    "PROD_HTTPS_PORT", "PROD_HTTPS_CA", "EPHEMERAL_HTTP_PORT", "EPHEMERAL_HTTPS_PORT",
)


def verify(url, curl, homepage, logs):
    health = f"{url}/api/healthz"
    print(f"Waiting for backend on {health} ...", flush=True)
    for attempt in range(60):
        if subprocess.run([*curl, health], stdout=subprocess.DEVNULL).returncode == 0:
            break
        if attempt < 59:
            time.sleep(1)
    else:
        print("Backend did not become ready in time", flush=True)
        subprocess.run([*logs, "logs"], check=False)
        return 1
    print("Backend is up", flush=True)
    for endpoint in (health, f"{url}/static/smoketest.txt"):
        subprocess.run([*curl, endpoint], stdout=subprocess.DEVNULL, check=True)
    body = subprocess.check_output([*curl, f"{url}/"], text=True)
    if not re.search(homepage, body, re.IGNORECASE):
        raise ValueError("Homepage does not match the application profile")
    return 0


def endpoint(options, values):
    def required(key):
        return require_input(values, key, options.common, options.private)

    def port(key):
        return require_port(required(key), key)

    curl = ["curl", "-fsS"]
    if options.route == "local-http":
        curl += ["-H", f"Host: {required('APP_HOST')}"]
        return f"http://127.0.0.1:{port('DEV_HTTP_PORT')}", curl, None

    ingress = required("HOST_INGRESS")
    if ingress not in ("0", "1"):
        raise ValueError("HOST_INGRESS must be 0 or 1")
    host = required("HOST_INGRESS_HOST")
    if options.route == "public-https":
        curl += ["--proto", "=https", "--proto-redir", "=https", "-L"]
        cert = values.get("PROD_HTTPS_CA")
        if ingress == "0":
            url = f"https://127.0.0.1:{port('PROD_HTTPS_PORT')}"
            cert = cert or "deploy/nginx/certs/server.crt"
        else:
            url = f"https://{host}"
        if cert:
            curl += ["--cacert", cert]
        return url, curl, None

    http = f"http://127.0.0.1:{port('EPHEMERAL_HTTP_PORT')}"
    curl += ["-H", f"Host: {host}"]
    if ingress == "1":
        return http, [*curl, "-H", "X-Forwarded-Proto: https"], (ingress, host, http, None)

    https_port = port("EPHEMERAL_HTTPS_PORT")
    cert = options.private.resolve().parent / "certs" / "server.crt"
    return (
        f"https://127.0.0.1:{https_port}",
        [*curl, "--cacert", str(cert)],
        (ingress, host, http, https_port),
    )


def verify_ingress(url, curl, compose, application, ingress):
    mode, host, http, https_port = ingress
    origin_curl = ["curl", "-sS", "-H", f"Host: {host}"]

    def headers(command, endpoint):
        return subprocess.check_output([*command, "-D", "-", "-o", "/dev/null", endpoint], text=True)

    if mode == "1":
        config = json.loads(subprocess.check_output([*compose, "config", "--format", "json"]))
        validate_ingress(config, config["services"][application]["environment"], public_host=host)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    parser.add_argument("homepage")
    parser.add_argument("--route", choices=("local-http", "public-https", "origin"), required=True)
    parser.add_argument("--setting", action="append", default=[])
    parser.add_argument("--overlays", nargs=2, metavar=("HOST", "STANDALONE"))
    parser.add_argument("--application", required=True)
    parser.add_argument("--evidence", nargs=4, metavar=("MANIFEST", "PROFILE", "PROJECT", "WEB"))
    parser.add_argument("--compose", nargs=argparse.REMAINDER, required=True)
    options = parser.parse_args()
    try:
        values = load_inputs(options.common, options.private, INPUT_KEYS, dict(item.split("=", 1) for item in options.setting))
        url, curl, ingress = endpoint(options, values)
        compose = options.compose
        if options.overlays:
            host_overlay, standalone_overlay = options.overlays
            overlay = host_overlay if ingress[0] == "1" else standalone_overlay
            if overlay:
                compose = [*compose, "-f", overlay]
        status = verify(url, curl, options.homepage, compose)
        if status != 0:
            return status
        app = options.application
        if ingress:
            verify_ingress(url, curl, compose, app, ingress)
        if options.evidence:
            manifest, profile, project, web = options.evidence
            containers = subprocess.check_output([*compose, "ps", "-q", app, web], text=True)
            record(SimpleNamespace(
                manifest=Path(manifest), profile=profile, project=project, backend=app, web=web,
                check="runtime-check", host_ingress=ingress[0], containers=containers, require_backup=False,
            ))
        return 0
    except (ValueError, KeyError, ConfigurationError, Rejected, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
