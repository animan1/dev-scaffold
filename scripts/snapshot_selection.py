"""Read Restic snapshots and record the newest snapshot's recovery inputs."""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from release_bundle import require


def snapshot_metadata(snapshot, prefix, length):
    values = [tag.removeprefix(prefix) for tag in snapshot["tags"] if tag.startswith(prefix)]
    require(
        len(values) == 1 and re.fullmatch(rf"[0-9a-f]{{{length}}}", values[0]),
        f"newest snapshot has missing or inconsistent {prefix.rstrip(':')} metadata",
    )
    return values[0]


def run_restic(image, repository, password, user, args):
    require(password, "supply the original repository password")
    require(
        re.fullmatch(r"[a-zA-Z0-9_./:-]+@sha256:[0-9a-f]{64}", image),
        "use the pinned Restic image",
    )
    require("," not in repository, "backup path cannot contain a comma")
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--user",
            user,
            "--env",
            "RESTIC_PASSWORD",
            "--mount",
            f"type=bind,source={repository},target=/publication,readonly",
            "--entrypoint",
            "restic",
            image,
            "-r",
            "/publication",
            "--no-cache",
            *args,
        ],
        text=True,
        capture_output=True,
        env={**os.environ, "RESTIC_PASSWORD": password},
    )
    if result.stderr:
        sys.stderr.write(result.stderr)
    result.check_returncode()
    require(
        "failed to load snapshot" not in result.stderr.lower(),
        "Restic skipped unreadable snapshots. Repair or replace the publication repository "
        "before selecting a recovery point.",
    )
    return result.stdout


def repository_snapshots(image, repository, password, user, host, tag):
    return json.loads(
        run_restic(
            image,
            repository,
            password,
            user,
            (
                "snapshots",
                "--no-lock",
                "--json",
                "--host",
                host,
                "--tag",
                tag,
                "--tag",
                f"{tag}-rollback",
            ),
        )
    )


def select(output, snapshots):
    require(output, "SELECT=newest requires ENV_FILE")
    path = Path(output).absolute()
    local = Path.cwd() / ".local"
    require(
        not local.is_symlink() and path.parent.resolve().is_relative_to(local),
        "recovery inputs must be written under .local in this checkout",
    )
    path.unlink(missing_ok=True)
    snapshots = snapshots()
    require(snapshots, "no snapshots for the configured deployment")
    selected = max(snapshots, key=lambda item: datetime.fromisoformat(item["time"]))
    snapshot = selected["id"]
    require(re.fullmatch(r"[0-9a-f]{64}", snapshot), "invalid newest snapshot ID")
    values = {
        "BACKUP_SNAPSHOT": snapshot,
        "RELEASE_REVISION": snapshot_metadata(selected, "release-revision:", 40),
        "RELEASE_IDENTITY": snapshot_metadata(selected, "release-identity:", 64),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            for name, value in values.items():
                stream.write(f"export {name}={shlex.quote(value)}\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"Selected snapshot {snapshot} for {values['RELEASE_REVISION']}. Recovery inputs: {path}")
