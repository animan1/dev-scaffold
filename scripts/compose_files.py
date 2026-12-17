"""Resolve the ordered Compose files for a scaffold application."""

import argparse
from pathlib import Path

from lifecycle_config import load_compose_settings


def compose_files(
    profile, backup_profile, *, development=False, postgres=False,
    development_backup=False, host_ingress=False, monitoring=None,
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
        if monitoring:
            files.append(monitoring)

    if backup_profile == "immutable-backup" and (not development or development_backup):
        files.extend((f"{backup}/compose.yml", f"{backup}/publication.compose.yml"))
        overlay = "development" if development else "monitor"
        files.append(f"{backup}/{overlay}.compose.yml")
    return files


def configured_files(common, private, development):
    settings = load_compose_settings(common, Path(private) if private else None)
    monitoring = settings.monitoring and settings.profile == "react-vite" and not development
    files = compose_files(
        settings.profile, settings.backup_profile, development=development,
        host_ingress=settings.host_ingress, postgres=settings.postgres,
        monitoring="deploy/docker-compose.external-monitoring.yml" if monitoring else None,
        development_backup=settings.development_backup,
    )
    return files, monitoring


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", required=True, type=Path)
    parser.add_argument("--dev", action="store_true", help="resolve the development Compose files")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--compose-arguments", action="store_true")
    options = parser.parse_args()
    try:
        files, monitoring = configured_files(options.common_env_file, options.env_file, options.dev)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if options.compose_arguments:
        arguments = [f"-f {path}" for path in files]
        if monitoring:
            arguments.append("--profile monitoring")
        print(*arguments)
    else:
        print(*files)


if __name__ == "__main__":
    main()
