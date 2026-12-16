"""Resolve the ordered Compose files for a scaffold application."""

import argparse
from pathlib import Path
from urllib.parse import urlsplit

from lifecycle_config import read_inputs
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=APPLICATIONS)
    parser.add_argument("--backup-profile", required=True, choices=BACKUPS)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--env-file")
    parser.add_argument("--host-ingress", action="store_true")
    parser.add_argument("--loopback", action="store_true")
    parser.add_argument("--monitoring")
    parser.add_argument("--ephemeral-ingress", choices=("0", "1", ""))
    options = vars(parser.parse_args())
    env_file = options.pop("env_file")
    ephemeral_ingress = options.pop("ephemeral_ingress")
    if ephemeral_ingress is not None:
        production = compose_files(**options)
        ephemeral = compose_files(**(options | {
            "host_ingress": ephemeral_ingress == "1", "loopback": True, "monitoring": None,
        }))
        if options["profile"] == "server-rendered-django":
            production.append("profiles/server-rendered-django/standalone.compose.yml")
        print(*sorted(set(production + ephemeral)))
        return
    try:
        keys = ("DATABASE_URL", "DEV_COMPOSE_PROFILES")
        inputs = read_inputs(Path(env_file), keys) if env_file else {}
    except FileNotFoundError:
        inputs = {}
    except (OSError, ValueError) as error:
        parser.error(str(error))
    postgres = urlsplit(inputs.get("DATABASE_URL", "")).scheme in ("postgres", "postgresql")
    development_backup = "backup" in inputs.get("DEV_COMPOSE_PROFILES", "").split()
    print(*compose_files(**options, postgres=postgres, development_backup=development_backup))


if __name__ == "__main__":
    main()
