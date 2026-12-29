"""Start the configured application using prepared local images."""

import argparse
import fcntl
import json
import subprocess
from pathlib import Path

from compose_files import compose_command
from deployment_history import deploy
from lifecycle_config import load_compose_settings
from migrate import application_command, database_command, validate_application
from profile_metadata import PROFILES
from release_bundle import Rejected
from validate_prod_config import ConfigurationError, prepare_backup_paths, validate_state_path, verify_deployment_state


def check_local_images(compose):
    images = subprocess.check_output([*compose, "config", "--images"], text=True).splitlines()
    for image in dict.fromkeys(images):
        result = subprocess.run(["docker", "image", "inspect", image], capture_output=True, check=False)
        if result.returncode:
            raise ConfigurationError(f"Missing runtime image {image}. Run make setup first.")


def up(settings, *, check_only=False, service=None):
    compose = compose_command(settings)
    directory = validate_state_path(settings.state_path)
    verify_deployment_state(directory)
    if settings.require_release_validation not in ("0", "1"):
        raise ConfigurationError("Missing or invalid REQUIRE_RELEASE_VALIDATION. Run make prepare-<env> first.")
    promotion = settings.require_release_validation == "1"
    if promotion and settings.manifest is None:
        raise ConfigurationError("Release validation requires a recorded release manifest.")
    with (directory / "deployment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = json.loads(subprocess.check_output([*compose, "config", "--format", "json"], text=True))
        services = config["services"]
        if settings.remote_db and ("remote-db-tunnel" not in services or "db" in services or "backup" in services):
            raise ConfigurationError("A database client requires the tunnel and cannot run a local database or backup worker.")
        runtime = validate_application(settings, config)
        prepare_backup_paths(config, fix=False)
        if settings.manifest is None:
            check_local_images(compose)
        profile = PROFILES[settings.profile]
        commands = []
        if not check_only:
            commands.append(application_command(compose, settings, "check", *(("--deploy",) if settings.manifest else ())))
            if not settings.remote_db:
                commands.append(application_command(compose, settings, "migrate"))
            if any(mount.get("target") == "/static" for mount in services[profile.application].get("volumes", ())):
                commands.append(application_command(compose, settings, "collectstatic", "--noinput", "--clear"))
            command = [*compose, "up", "-d"]
            if service:
                command.append("--no-deps")
            command.extend(("--no-build", "--pull", "never"))
            if service:
                command.append(service)
            commands.append(command)
        return deploy(
            directory, settings, commands, "backup" in services, runtime, False,
            (profile.application, profile.web) if promotion else None,
            database_command=database_command(compose, services),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--check-only", action="store_true")
    options = parser.parse_args()
    try:
        return up(load_compose_settings(options.common_env_file, options.env_file, options.manifest),
                  check_only=options.check_only)
    except (ConfigurationError, KeyError, ValueError, OSError, Rejected, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Startup failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
