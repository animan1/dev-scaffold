"""Resolve the ordered Compose files for a scaffold application."""

import argparse
from pathlib import Path
from urllib.parse import urlsplit

from lifecycle_config import load_inputs, read_inputs, require_input
from profile_metadata import APPLICATIONS, BACKUPS


def compose_files(
    profile, backup_profile, *, development=False, postgres=False,
    development_backup=False, host_ingress=False, loopback=False, monitoring=None,
):
    django = "profiles/server-rendered-django"
    backup = "profiles/immutable-backup"
    if development:
        files = ["deploy/docker-compose.dev.yml"]
        if profile == "server-rendered-django":
            files = [f"{django}/compose.yml"]
        elif postgres:
            files.append("deploy/docker-compose.dev-postgres.yml")
    elif profile == "server-rendered-django":
        files = [f"{django}/release.compose.yml"]
        if not host_ingress:
            files.append(f"{django}/standalone.compose.yml")
    else:
        files = ["deploy/docker-compose.prod.yml", "deploy/docker-compose.release.yml"]
        if host_ingress:
            files.append("deploy/docker-compose.host-ingress.yml")
        elif loopback:
            files.append("deploy/docker-compose.ephemeral.yml")
        if monitoring:
            files.append(monitoring)

    if backup_profile == "immutable-backup" and (not development or development_backup):
        files.extend((f"{backup}/compose.yml", f"{backup}/publication.compose.yml"))
        overlay = "development" if development else "monitor"
        files.append(f"{backup}/{overlay}.compose.yml")
    return files


def configured_files(common, private, **options):
    keys = ("SCAFFOLD_PROFILE", "SCAFFOLD_BACKUP_PROFILE", "DATABASE_URL", "DEV_COMPOSE_PROFILES")
    inputs = load_inputs(common, Path(private), keys) if private else read_inputs(common, keys)
    profile = require_input(inputs, "SCAFFOLD_PROFILE", common, private)
    backup = require_input(inputs, "SCAFFOLD_BACKUP_PROFILE", common, private)
    if profile not in APPLICATIONS or backup not in BACKUPS:
        raise ValueError("Unknown scaffold application or backup profile")
    postgres = urlsplit(inputs.get("DATABASE_URL", "")).scheme in ("postgres", "postgresql")
    return compose_files(
        profile, backup, **options, postgres=postgres,
        development_backup="backup" in inputs.get("DEV_COMPOSE_PROFILES", "").split(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", required=True, type=Path)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--host-ingress", action="store_true")
    parser.add_argument("--loopback", action="store_true")
    parser.add_argument("--monitoring")
    parser.add_argument("--ephemeral-ingress", choices=("0", "1", ""))
    parser.add_argument("--ephemeral-env-file", type=Path)
    options = vars(parser.parse_args())
    env_file = options.pop("env_file")
    ephemeral_ingress = options.pop("ephemeral_ingress")
    common = options.pop("common_env_file")
    ephemeral_env = options.pop("ephemeral_env_file")
    try:
        files = configured_files(common, env_file, **options)
        if ephemeral_ingress is not None:
            ephemeral = configured_files(
                common, ephemeral_env or env_file, host_ingress=ephemeral_ingress == "1", loopback=True,
            )
            if "profiles/server-rendered-django/release.compose.yml" in files:
                files.append("profiles/server-rendered-django/standalone.compose.yml")
            files = sorted(set(files + ephemeral))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(*files)


if __name__ == "__main__":
    main()
