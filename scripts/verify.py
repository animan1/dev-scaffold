"""Verify an application using explicit connection settings."""

import argparse
import re
import shlex
import subprocess
import time
from pathlib import Path


PRIVATE_KEYS = ("APP_HOST", "DEV_HTTP_PORT")
REQUIRED_KEYS = (*PRIVATE_KEYS, "VERIFY_BIND_HOST")


def read_inputs(path, keys):
    values = {}
    for line in path.read_text().splitlines():
        key, separator, value = line.strip().removeprefix("export ").partition("=")
        if separator and key.strip() in keys:
            words = shlex.split(value, comments=True)
            if len(words) > 1:
                raise ValueError(f"Invalid {key.strip()} in {path}")
            values[key.strip()] = words[0] if words else ""
    return values


def load_inputs(common, private, overrides):
    values = read_inputs(common, REQUIRED_KEYS)
    if private.exists():
        private_values = read_inputs(private, REQUIRED_KEYS)
        if "VERIFY_BIND_HOST" in private_values:
            raise ValueError(f"VERIFY_BIND_HOST belongs in {common}, not {private}")
        values.update(private_values)
    values.update({key: value for key, value in overrides.items() if value is not None})
    for key in REQUIRED_KEYS:
        if not values.get(key):
            raise ValueError(f"Missing {key}. Checked {common} and {private}.")
    return values


def verify(bind_host, port, host_header, homepage, logs):
    url = f"http://{bind_host}:{port}"
    curl = ["curl", "-fsS", "-H", f"Host: {host_header}"]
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common", type=Path)
    parser.add_argument("private", type=Path)
    parser.add_argument("homepage")
    parser.add_argument("--app-host")
    parser.add_argument("--port")
    parser.add_argument("--compose", nargs=argparse.REMAINDER, required=True)
    options = parser.parse_args()
    try:
        inputs = load_inputs(
            options.common,
            options.private,
            {"APP_HOST": options.app_host, "DEV_HTTP_PORT": options.port},
        )
        port = int(inputs["DEV_HTTP_PORT"])
        if not 1 <= port <= 65535:
            raise ValueError("DEV_HTTP_PORT must be a TCP port from 1 to 65535")
        return verify(
            inputs["VERIFY_BIND_HOST"], port, inputs["APP_HOST"], options.homepage, options.compose
        )
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
