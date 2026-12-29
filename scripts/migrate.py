"""Apply migrations using the prepared runtime configuration."""

import argparse
import fcntl
import json
import subprocess
from pathlib import Path

from check_release_images import check_deployment
from compose_files import compose_command
from deployment_history import deploy
from lifecycle_config import load_compose_settings
from profile_metadata import PROFILES
from release_bundle import Rejected
from validate_prod_config import ConfigurationError, validate_runtime, validate_state_path, verify_deployment_state


def validate_application(settings, config):
    profile = PROFILES[settings.profile]
    if settings.manifest:
        return check_deployment(
            config, settings.manifest, settings.profile, (profile.application, profile.web),
            "backup" in config["services"], settings,
        )
    validate_runtime(config, settings, profile.application)
    return None


def database_command(compose, services):
    database = "remote-db-tunnel" if "remote-db-tunnel" in services else "db"
    if database in services:
        return [*compose, "up", "-d", "--wait", "--no-build", "--pull", "never", database]
    return None


def application_command(compose, settings, *arguments):
    return [*compose, "run", "--rm", "--no-deps", "--pull", "never",
            PROFILES[settings.profile].application, "python", "-m", "app.manage", *arguments]


def migrate(settings):
    settings.require_local_database()
    compose = compose_command(settings)
    directory = validate_state_path(settings.state_path)
    verify_deployment_state(directory)
    with (directory / "deployment.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = json.loads(subprocess.check_output([*compose, "config", "--format", "json"], text=True))
        services = config["services"]
        runtime = validate_application(settings, config)
        return deploy(
            directory, settings, [application_command(compose, settings, "migrate")],
            "backup" in services, runtime, True, None, database_command=database_command(compose, services),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    options = parser.parse_args()
    try:
        return migrate(load_compose_settings(options.common_env_file, options.env_file, options.manifest))
    except (ConfigurationError, KeyError, ValueError, OSError, Rejected, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Migration failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
