"""Refresh the selected profile's Docker image pins and package locks."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess


IMAGE = re.compile(
    r"^(?P<prefix>ARG \w+_IMAGE=|UV_IMAGE \?= | +image: )"
    r"(?P<source>[\w./:-]+:[\w.-]+)(?:@sha256:[0-9a-f]{64})?$",
    re.MULTILINE,
)
BACKUP_PIN = re.compile(
    r"^(?P<prefix>BACKUP_\w+_IMAGE \?= \$\((?P<variable>BACKUP_\w+_SOURCE)\))"
    r"@sha256:[0-9a-f]{64}$",
    re.MULTILINE,
)
BACKUP_SOURCE = re.compile(r"^(BACKUP_\w+_SOURCE) \?= ([\w./:-]+)$", re.MULTILINE)


def lock_dependencies(project, frontend, files):
    pins = {}

    def digest(source):
        if source not in pins:
            manifest = subprocess.check_output(
                [
                    "docker",
                    "buildx",
                    "imagetools",
                    "inspect",
                    source,
                    "--format",
                    "{{json .Manifest}}",
                ],
                text=True,
            )
            value = json.loads(manifest)["digest"]
            if not isinstance(value, str) or not re.fullmatch(
                r"sha256:[0-9a-f]{64}", value
            ):
                raise ValueError(f"No valid registry digest for {source}")
            pins[source] = value
        return pins[source]

    tools = {}
    updates = {}
    for path in files:
        original = path.read_text()
        backup_sources = dict(BACKUP_SOURCE.findall(original))

        def image_pin(match):
            prefix, source = match["prefix"], match["source"]
            pin = f"{source}@{digest(source)}"
            if prefix.startswith(("UV_IMAGE ", "ARG NODE_IMAGE=")):
                tools[prefix.strip()] = pin
            return prefix + pin

        updated = IMAGE.sub(image_pin, original)
        updated = BACKUP_PIN.sub(
            lambda match: f"{match['prefix']}@{digest(backup_sources[match['variable']])}",
            updated,
        )
        if updated != original:
            updates[path] = updated

    docker = [
        "docker",
        "run",
        "--rm",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--volume",
        f"{Path.cwd()}:/workspace",
        "--tmpfs",
        "/tmp:rw,mode=1777",
        "--env",
        "HOME=/tmp",
    ]
    commands = [
        docker
        + [
            "--workdir",
            "/workspace",
            "--env",
            "UV_CACHE_DIR=/tmp/uv-cache",
            "--env",
            "UV_PROJECT_ENVIRONMENT=/tmp/lock-env",
            "--entrypoint",
            "/usr/local/bin/uv",
            tools["UV_IMAGE ?="],
            "lock",
            "--project",
            project,
        ]
    ]
    locks = [Path(project) / "uv.lock"]
    if frontend:
        locks.append(Path(frontend) / "pnpm-lock.yaml")
        commands.append(
            docker
            + [
                "--workdir",
                f"/workspace/{frontend}",
                "--env",
                "COREPACK_HOME=/tmp/corepack",
                "--env",
                "CI=true",
                tools["ARG NODE_IMAGE="],
                "corepack",
                "pnpm",
                "install",
                "--lockfile-only",
                "--ignore-scripts",
                "--modules-dir=/tmp/deps-lock-node-modules",
            ]
        )

    originals = {
        path: path.read_bytes() if path.exists() else None
        for path in [*locks, *updates]
    }
    try:
        for command in commands:
            subprocess.run(command, check=True)
        for path, content in updates.items():
            path.write_text(content)
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        for path, content in originals.items():
            if content is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or path.read_bytes() != content:
                path.write_bytes(content)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-project", required=True)
    parser.add_argument("--frontend")
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        lock_dependencies(args.python_project, args.frontend, args.files)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Dependency refresh failed: {error}\n")
