"""Record verified local image identities for the normal release deploy workflow."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def inspect_image(reference, role, revision, platform, user):
    info = json.loads(
        subprocess.check_output(["docker", "image", "inspect", reference], text=True)
    )[0]
    if user and info["Config"].get("User") != user:
        raise ValueError(f"{role} image must run as {user}")
    if (info["Config"].get("Labels") or {}).get("org.opencontainers.image.revision") != revision:
        raise ValueError(f"{role} image revision does not match source")
    actual = info["Os"] + "/" + info["Architecture"]
    if platform and actual != platform:
        raise ValueError(f"{role} image architecture is {actual}, expected {platform}")
    if not re.fullmatch("sha256:[0-9a-f]{64}", info["Id"]):
        raise ValueError(f"{role} image has no immutable local identity")
    return info["Id"]


def record(options):
    if not re.fullmatch("[0-9a-f]{40}", options.revision):
        raise ValueError("a full committed revision is required")
    roles = ("backend", "web", "backup") if getattr(options, "backup", None) else ("backend", "web")
    images = {
        role: inspect_image(
            getattr(options, role),
            role,
            options.revision,
            options.platform,
            "scaffold-backup" if role == "backup" else getattr(options, role + "_user"),
        )
        for role in roles
    }
    values = {
        "SCAFFOLD_PROFILE": options.profile,
        "RELEASE_REVISION": options.revision,
        "RELEASE_IMAGE_PREFIX": options.prefix,
        "RELEASE_BACKEND_IMAGE": images["backend"],
        "RELEASE_WEB_IMAGE": images["web"],
    }
    if "backup" in images:
        values["BACKUP_IMAGE"] = images["backup"]
    if any(not re.fullmatch("[a-zA-Z0-9_./:@+-]+", value) for value in values.values()):
        raise ValueError("unsafe release manifest value")
    output = Path(options.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write("".join(f"{key}={value}\n" for key, value in values.items()))
        os.replace(temporary, output)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    print(f"Recorded local content-pinned release: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("revision", "profile", "prefix", "backend", "web", "output"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--platform")
    parser.add_argument("--backup")
    parser.add_argument("--backend-user")
    parser.add_argument("--web-user")
    record(parser.parse_args())


if __name__ == "__main__":
    main()
