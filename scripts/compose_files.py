"""Resolve the ordered Compose files for a scaffold application."""

import argparse
import os
import re
import subprocess
from pathlib import Path

from lifecycle_config import load_compose_settings

EXTERNAL_MONITORING_FILE = "deploy/docker-compose.external-monitoring.yml"


def compose_files(
    profile, backup_profile, *, development=False, postgres=False,
    development_backup=False, host_ingress=False, monitoring=None, postgres_listener=False,
):
    django = "profiles/server-rendered-django"
    backup = "profiles/immutable-backup"
    if development:
        files = ["deploy/docker-compose.dev.yml"]
        if profile == "server-rendered-django":
            files = [f"{django}/compose.yml"]
        elif postgres:
            files.append("deploy/docker-compose.dev-postgres.yml")
        elif postgres_listener:
            raise ValueError("POSTGRES_LOOPBACK_PORT requires a local PostgreSQL service.")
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
    if postgres_listener:
        files.append("deploy/remote-db/listen.compose.yml")
    return files


def configured_files(settings, development):
    monitoring = settings.monitoring and settings.profile == "react-vite" and not development
    files = compose_files(
        settings.profile, settings.backup_profile, development=development,
        host_ingress=settings.host_ingress,
        postgres=settings.database_listener or (settings.postgres and not settings.remote_db),
        monitoring=EXTERNAL_MONITORING_FILE if monitoring else None,
        development_backup="backup" in settings.development_profiles,
        postgres_listener=settings.postgres_listener,
    )
    if settings.database_listener:
        files.append("deploy/remote-db/listen.compose.yml")
    if settings.remote_db:
        files.extend(("deploy/remote-db/compose.yml", f"deploy/remote-db/{settings.profile}.compose.yml"))
        if not development or settings.profile != "react-vite":
            files.append("deploy/remote-db/monitor.compose.yml")
        if not development:
            files.append("deploy/remote-db/release.compose.yml")
    return files, monitoring


def compose_command(settings, *, external_monitoring=False, require_manifest=True):
    if settings.private is None or not settings.private.is_file():
        raise ValueError(f"Missing environment settings: {settings.private}. Run make prepare-<env> first.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", settings.compose_project):
        raise ValueError("Missing or invalid COMPOSE_PROJECT_NAME. Run make prepare-<env>.")
    if settings.application_source not in ("checkout", "release"):
        raise ValueError("Missing or invalid APPLICATION_SOURCE. Run make prepare-<env>.")
    development = settings.application_source == "checkout"
    if development and settings.manifest is not None:
        raise ValueError("APPLICATION_SOURCE=checkout does not accept a release manifest.")
    if not development and settings.manifest is None and require_manifest:
        raise ValueError("APPLICATION_SOURCE=release requires a release manifest.")
    if settings.manifest is not None and not settings.manifest.is_file():
        raise ValueError(f"Missing release manifest {settings.manifest}. Run make build or make download first.")
    files, monitoring = configured_files(settings, development)
    command = ["env", f"COMPOSE_PROJECT_NAME={settings.compose_project}"]
    if settings.remote_db:
        command.append(f"REMOTE_DB_BUILD_CONTEXT={Path.cwd()}")
    if external_monitoring:
        if EXTERNAL_MONITORING_FILE not in files:
            files.append(EXTERNAL_MONITORING_FILE)
        monitoring = True
        command.append(f"MONITOR_SECRETS_DIR={Path('deploy/secrets').resolve()}")
    if development:
        git_dir = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], text=True
        ).strip()
        command.extend((f"GIT_COMMON_DIR={git_dir}", f"HOST_UID={os.getuid()}", f"HOST_GID={os.getgid()}"))
    else:
        command.append(f"PROD_ENV_FILE={settings.private.resolve()}")
    directory = "." if settings.profile == "server-rendered-django" else "deploy"
    command.extend(("docker", "compose", "--project-directory", directory))
    for path in files:
        command.extend(("-f", path))
    if monitoring:
        command.extend(("--profile", "monitoring"))
    if development:
        command.extend(settings.development_profiles)
    command.extend(("--env-file", str(settings.common), "--env-file", str(settings.private)))
    if settings.manifest is not None:
        command.extend(("--env-file", str(settings.manifest)))
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", required=True, type=Path)
    parser.add_argument("--dev", action="store_true", help="resolve the development Compose files")
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--compose-arguments", action="store_true")
    options = parser.parse_args()
    try:
        settings = load_compose_settings(options.common_env_file, Path(options.env_file) if options.env_file else None)
        files, monitoring = configured_files(settings, options.dev)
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
