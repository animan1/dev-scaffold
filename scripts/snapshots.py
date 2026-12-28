"""List recoverable database snapshots without starting application services."""

import argparse
import json
import re
import shlex
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from backup import backup_runtime, disabled_backup_message
from compose_files import compose_command
from lifecycle_config import load_compose_settings
from validate_prod_config import ConfigurationError


def snapshot_records(settings, make):
    # Recovery selects a revision before a release manifest is available.
    image = f"local/{settings.compose_project}-backup:dev"
    compose = compose_command(settings, require_manifest=False)
    compose.insert(1, f"RELEASE_BACKUP_IMAGE={image}")
    if settings.application_source == "release":
        # Resolve the model without pulling or starting the application images.
        compose[1:1] = [f"RELEASE_BACKEND_IMAGE={image}", f"RELEASE_WEB_IMAGE={image}"]
    if backup_runtime(settings, compose=compose) is None:
        raise ConfigurationError(disabled_backup_message(settings))
    subprocess.run(
        [
            *make,
            "build-backup-image",
            f"SCAFFOLD_PROFILE={settings.profile}",
            f"SCAFFOLD_BACKUP_PROFILE={settings.backup_profile}",
            f"RELEASE_BACKUP_IMAGE={image}",
        ],
        check=True,
    )
    return repository_snapshots(compose)


def repository_snapshots(compose):
    return json.loads(
        subprocess.check_output(
            [
                *compose,
                "run",
                "--rm",
                "--no-deps",
                "--pull",
                "never",
                "--entrypoint",
                "sh",
                "backup",
                "-ec",
                'restic snapshots --no-lock --json --host "$BACKUP_HOST" '
                '--tag "$BACKUP_TAG" --tag "$BACKUP_TAG-rollback"',
            ],
            text=True,
        )
    )


def snapshot_revision(snapshot):
    tags = snapshot.get("tags") or []
    revisions = [
        tag.removeprefix("release-revision:")
        for tag in tags
        if tag.startswith("release-revision:")
    ]
    identities = [
        tag.removeprefix("release-identity:")
        for tag in tags
        if tag.startswith("release-identity:")
    ]
    if (
        len(revisions) != 1
        or not re.fullmatch(r"[0-9a-f]{40}", revisions[0])
        or len(identities) != 1
        or not re.fullmatch(r"[0-9a-f]{64}", identities[0])
    ):
        raise ValueError("Snapshot has missing or inconsistent release metadata.")
    return revisions[0]


def write_selection(output, snapshot):
    identifier = snapshot["id"]
    if not re.fullmatch(r"[0-9a-f]{64}", identifier):
        raise ValueError("Invalid snapshot ID.")
    revision = snapshot_revision(snapshot)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=output.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(f"export BACKUP_SNAPSHOT={shlex.quote(identifier)}\n")
            stream.write(f"export RELEASE_REVISION={shlex.quote(revision)}\n")
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("make")
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--select", default="")
    parser.add_argument("--output", type=Path)
    parser.add_argument("environment", choices=("dev", "prod", "ephemeral"))
    options = parser.parse_args()
    try:
        if options.select not in ("", "newest") or bool(options.select) != bool(
            options.output
        ):
            raise ValueError(
                "Use SELECT=newest with ENV_FILE to select a recovery point."
            )
        if options.output is not None:
            if options.output.resolve() in (
                options.common_env_file.resolve(),
                options.env_file.resolve(),
            ):
                raise ValueError(
                    "The selection output must be distinct from the prepared configuration."
                )
            options.output.unlink(missing_ok=True)
        make = [
            options.make,
            "-f",
            str(Path(__file__).resolve().parents[1] / "Makefile"),
        ]
        subprocess.run(
            [*make, "check-project", f"ENV={options.environment.upper()}"],
            check=True,
        )
        settings = load_compose_settings(options.common_env_file, options.env_file)
        records = snapshot_records(settings, make)
        if options.select:
            if not records:
                raise ValueError("No recoverable snapshots found.")
            newest = max(
                records, key=lambda record: datetime.fromisoformat(record["time"])
            )
            write_selection(options.output, newest)
        else:
            for record in records:
                try:
                    revision = snapshot_revision(record)
                except ValueError:
                    revision = "unknown"
                print(record["id"], record["time"], revision)
    except (
        ConfigurationError,
        ValueError,
        KeyError,
        OSError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Snapshot selection failed: {error}\n")


if __name__ == "__main__":
    main()
