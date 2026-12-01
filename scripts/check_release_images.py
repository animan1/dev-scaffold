"""Verify the application images in the recorded release without pulling them."""

import argparse
import re
import subprocess
from pathlib import Path

from record_local_release import inspect_image
from release_bundle import Rejected, manifest_values


def check(options):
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

    platform = (
        options.platform
        or subprocess.check_output(
            ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], text=True
        ).strip()
    )
    image_ids = {}
    for role, reference in images.items():
        image_id = inspect_image(
            reference, role, revision, platform, getattr(options, f"{role}_user")
        )
        if reference.startswith("sha256:") and image_id != reference:
            raise ValueError(f"{role} image ID does not match the recorded ID")
        image_ids[role] = image_id

    for role, tool in (("backend", "python"), ("backend", "gunicorn"), ("web", "nginx")):
        flag = "-v" if tool == "nginx" else "--version"
        subprocess.run(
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
            check=True,
        )
    print(f"Verified recorded application images for {revision} on {platform}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--platform")
    parser.add_argument("--backend-user")
    parser.add_argument("--web-user")
    try:
        check(parser.parse_args())
    except (OSError, Rejected, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Image check failed: {error}\n")


if __name__ == "__main__":
    main()
