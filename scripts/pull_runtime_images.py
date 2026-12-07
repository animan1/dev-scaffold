"""Prepare digest-pinned dependency images declared by the release Compose files."""

import argparse
import os
import subprocess
from pathlib import Path

from check_release_images import PINNED_IMAGE, engine_platform
from lock_dependencies import IMAGE


def prepare(context, files, platform, *, pull=True):
    images = {}
    for path in files:
        for match in IMAGE.finditer((context / path).read_text()):
            if match["prefix"].strip() != "image:":
                continue
            reference = match[0].removeprefix(match["prefix"])
            if not PINNED_IMAGE.fullmatch(reference):
                raise ValueError(f"Pin runtime image {reference} in {path} before building")
            images[reference] = None

    platform = platform or os.environ.get("DOCKER_DEFAULT_PLATFORM") or engine_platform()
    for reference in images:
        local = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", reference],
            capture_output=True,
            text=True,
            check=False,
        )
        if local.returncode != 0 or local.stdout.strip() != platform:
            if not pull:
                raise ValueError(
                    f"Runtime image {reference} is not available locally for {platform}"
                )
            subprocess.run(["docker", "pull", "--platform", platform, reference], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("context", type=Path)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--platform")
    options = parser.parse_intermixed_args()
    try:
        prepare(options.context, options.files, options.platform)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Runtime image preparation failed: {error}\n")


if __name__ == "__main__":
    main()
