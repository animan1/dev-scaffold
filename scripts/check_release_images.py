"""Verify the application images in the recorded release without pulling them."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from time import time

from lifecycle_config import load_compose_settings
from record_local_release import inspect_image
from release_bundle import Rejected, manifest_values, write_json_atomic
from release_bundle import image_id as validate_image_id
from validate_prod_config import ConfigurationError, validate_runtime, validate_release_tls

PINNED_IMAGE = re.compile(r"(?:[a-zA-Z0-9_./:-]+@)?sha256:[0-9a-f]{64}")


def recorded_images(options):
    return release_references(
        manifest_values(options.manifest), options.profile, options.require_backup
    )


def release_references(values, profile, require_backup):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if values.get("RELEASE_REVISION") != revision:
        raise ValueError("recorded release revision does not match HEAD")
    if values.get("SCAFFOLD_PROFILE") != profile:
        raise ValueError("recorded release profile does not match the selected profile")
    images = {}
    roles = (
        ("backend", "web", "backup")
        if (require_backup or "RELEASE_BACKUP_IMAGE" in values)
        else ("backend", "web")
    )
    for role in roles:
        reference = values.get(f"RELEASE_{role.upper()}_IMAGE", "")
        if not PINNED_IMAGE.fullmatch(reference):
            raise ValueError(f"{role} image must have a pinned ID or digest")
        images[role] = reference
    return revision, images


def inspect_recorded_image(reference, role, revision, platform, user=None):
    identity = inspect_image(reference, role, revision, platform, user)
    if reference.startswith("sha256:") and identity != reference:
        raise ValueError(f"{role} image ID does not match the recorded ID")
    return identity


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
        user = "scaffold-backup" if role == "backup" else getattr(options, f"{role}_user")
        image_ids[role] = inspect_recorded_image(reference, role, revision, platform, user)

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
    probes = [
        ("backend", "python", "--version"),
        ("backend", "gunicorn", "--version"),
        ("web", "nginx", "-v"),
    ]
    if "backup" in images:
        probes.extend(
            [
                ("backup", "pg_dump", "--version"),
                ("backup", "restic", "version"),
                ("backup", "rclone", "version"),
            ]
        )
    cached_versions = cached.get("versions") if isinstance(cached, dict) else None
    if (
        isinstance(cached_versions, dict)
        and all(isinstance(cached_versions.get(tool), str) for _, tool, _ in probes)
        and all(cached.get(key) == value for key, value in identity.items())
    ):
        for _, tool, _ in probes:
            print(cached_versions[tool])
        print(f"Reused image validation for {revision} on {platform}")
        return

    versions = {}
    for role, tool, flag in probes:
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                *(["--tmpfs", "/var/lib/postgresql/data"] if role == "backup" else []),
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


def check_deployment(config, manifest, profile, deployment_services, require_backup, settings=None, only_service=None):
    revision, images = release_references(manifest_values(manifest), profile, require_backup)
    services = config["services"]
    backend, web = deployment_services
    release_services = [("backend", backend), ("web", web)]
    if require_backup:
        release_services.extend([("backup", "backup"), ("backup", "backup-init")])
    for role, service in release_services:
        if services.get(service, {}).get("image") != images[role]:
            raise ValueError(f"{service} must use its recorded release image")
    if services[backend].get("environment", {}).get("RELEASE_REVISION") != revision:
        raise ValueError(f"{backend} must report the recorded release revision")
    if settings is not None:
        validate_runtime(config, settings, backend)
        if not settings.host_ingress:
            validate_release_tls(config)
    if only_service:
        if only_service not in services:
            raise ValueError(f"release does not configure service {only_service}")
        services = {only_service: services[only_service]}
    return runtime_inventory(services)


def runtime_inventory(services, *, require_pinned=True):
    default_platform = os.environ.get("DOCKER_DEFAULT_PLATFORM") or engine_platform()
    runtime_images = {}
    for name, service in services.items():
        reference = service.get("image", "")
        if require_pinned and not PINNED_IMAGE.fullmatch(reference):
            raise ValueError(f"{name} runtime image must have a pinned ID or digest")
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
            raise ValueError(f"load the runtime image for {name} before startup") from None
        if actual != expected:
            raise ValueError(f"{name} image architecture is {actual}, expected {expected}")
        durable_id = validate_image_id(identity)
        if reference.startswith("sha256:") and reference != durable_id:
            raise ValueError(f"{name} image ID does not match the recorded ID")
        runtime_images[name] = {"id": durable_id, "reference": reference, "platform": actual}
    return runtime_images


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--platform")
    parser.add_argument("--backend-user")
    parser.add_argument("--web-user")
    parser.add_argument("--require-backup", action="store_true")
    parser.add_argument("--deployment-services", nargs=2, metavar=("BACKEND", "WEB"))
    parser.add_argument("--only-service")
    parser.add_argument("--validate-config", nargs=2, type=Path, metavar=("COMMON_ENV_FILE", "ENV_FILE"))
    options = parser.parse_args()
    try:
        if options.deployment_services:
            settings = load_compose_settings(*options.validate_config) if options.validate_config else None
            inventory = check_deployment(
                json.load(sys.stdin), options.manifest, options.profile, options.deployment_services,
                options.require_backup, settings, options.only_service,
            )
            print(json.dumps(inventory, sort_keys=True))
        else:
            check(options)
    except (
        ConfigurationError,
        KeyError,
        OSError,
        Rejected,
        ValueError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Image check failed: {error}\n")


if __name__ == "__main__":
    main()
