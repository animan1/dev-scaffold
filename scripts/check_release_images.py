"""Verify the application images in the recorded release without pulling them."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from time import time

from record_local_release import inspect_image
from release_bundle import Rejected, manifest_values, write_json_atomic
from release_bundle import image_id as validate_image_id


def recorded_images(options):
    values = manifest_values(options.manifest)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if values.get("RELEASE_REVISION") != revision:
        raise ValueError("recorded release revision does not match HEAD")
    if values.get("SCAFFOLD_PROFILE") != options.profile:
        raise ValueError("recorded release profile does not match the selected profile")
    images = {}
    for role in ("backend", "web"):
        reference = values.get(f"RELEASE_{role.upper()}_IMAGE", "")
        if not re.fullmatch(r"(?:[a-zA-Z0-9_./:-]+@)?sha256:[0-9a-f]{64}", reference):
            raise ValueError(f"{role} image must have a pinned ID or digest")
        images[role] = reference
    return revision, images


def engine_platform():
    return subprocess.check_output(
        ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], text=True
    ).strip()


def check(options):
    evidence = options.manifest.with_suffix(".image-check.json")
    revision, images = recorded_images(options)
    platform = options.platform or engine_platform()
    image_ids = {}
    for role, reference in images.items():
        image_id = inspect_image(
            reference, role, revision, platform, getattr(options, f"{role}_user")
        )
        if reference.startswith("sha256:") and image_id != reference:
            raise ValueError(f"{role} image ID does not match the recorded ID")
        image_ids[role] = image_id

    identity = {
        "schema": 1,
        "revision": revision,
        "profile": options.profile,
        "platform": platform,
        "image_ids": image_ids,
    }
    try:
        cached = json.loads(evidence.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        cached = None
    probes = (("backend", "python"), ("backend", "gunicorn"), ("web", "nginx"))
    cached_versions = cached.get("versions") if isinstance(cached, dict) else None
    if (
        isinstance(cached_versions, dict)
        and all(isinstance(cached_versions.get(tool), str) for _, tool in probes)
        and all(cached.get(key) == value for key, value in identity.items())
    ):
        for _, tool in probes:
            print(cached_versions[tool])
        print(f"Reused image validation for {revision} on {platform}")
        return

    versions = {}
    for role, tool in probes:
        flag = "-v" if tool == "nginx" else "--version"
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                "--platform",
                platform,
                "--entrypoint",
                tool,
                image_ids[role],
                flag,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        print(result.stdout, end="", flush=True)
        result.check_returncode()
        versions[tool] = result.stdout.strip()
    write_json_atomic(
        evidence,
        {
            **identity,
            "versions": versions,
            "passed_at": time(),
        },
    )
    print(f"Verified recorded application images for {revision} on {platform}")


def check_deployment(options):
    revision, images = recorded_images(options)
    services = json.load(sys.stdin)["services"]
    backend, web = options.deployment_services
    for role, service in (("backend", backend), ("web", web)):
        if services.get(service, {}).get("image") != images[role]:
            raise ValueError(f"{service} must use its recorded release image")
    if services[backend].get("environment", {}).get("RELEASE_REVISION") != revision:
        raise ValueError(f"{backend} must report the recorded release revision")
    default_platform = os.environ.get("DOCKER_DEFAULT_PLATFORM") or engine_platform()
    runtime_images = {}
    for name, service in services.items():
        reference = service.get("image")
        if not reference:
            raise ValueError(f"{name} must have a local runtime image")
        expected = service.get("platform") or default_platform
        try:
            actual, identity = subprocess.check_output(
                [
                    "docker",
                    "image",
                    "inspect",
                    "--format",
                    "{{.Os}}/{{.Architecture}} {{.Id}}",
                    reference,
                ],
                text=True,
            ).split()
        except subprocess.CalledProcessError:
            raise ValueError(f"load the runtime image for {name} before running up-prod") from None
        if actual != expected:
            raise ValueError(f"{name} image architecture is {actual}, expected {expected}")
        durable_id = validate_image_id(identity)
        if reference.startswith("sha256:") and reference != durable_id:
            raise ValueError(f"{name} image ID does not match the recorded ID")
        runtime_images[name] = {"id": durable_id, "reference": reference, "platform": actual}
    print(json.dumps(runtime_images, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--platform")
    parser.add_argument("--backend-user")
    parser.add_argument("--web-user")
    parser.add_argument("--deployment-services", nargs=2, metavar=("BACKEND", "WEB"))
    options = parser.parse_args()
    try:
        if options.deployment_services:
            check_deployment(options)
        else:
            check(options)
    except (OSError, Rejected, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Image check failed: {error}\n")


if __name__ == "__main__":
    main()
