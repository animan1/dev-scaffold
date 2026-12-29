"""Start one configured service using the prepared runtime images."""

import argparse
import json
import subprocess
from pathlib import Path

from check_release_images import check_deployment, runtime_inventory
from compose_files import compose_command
from lifecycle_config import load_compose_settings
from profile_metadata import PROFILES
from release_bundle import Rejected
from up import up
from validate_prod_config import ConfigurationError, validate_runtime


def require_backup_dependencies(compose):
    database = subprocess.check_output([*compose, "ps", "-q", "db"], text=True).strip()
    initializer = subprocess.check_output(
        [*compose, "ps", "--all", "-q", "backup-init"], text=True
    ).strip()
    if (
        not database
        or subprocess.check_output(
            [
                "docker",
                "container",
                "inspect",
                "--format",
                "{{.State.Health.Status}}",
                database,
            ],
            text=True,
        ).strip()
        != "healthy"
    ):
        raise ConfigurationError(
            "Start the database and wait for it to be healthy before starting the backup worker."
        )
    if (
        not initializer
        or subprocess.check_output(
            [
                "docker",
                "container",
                "inspect",
                "--format",
                "{{.State.Status}}:{{.State.ExitCode}}",
                initializer,
            ],
            text=True,
        ).strip()
        != "exited:0"
    ):
        raise ConfigurationError(
            "Run the full environment startup to initialize backup storage before starting the backup worker."
        )


def up_service(settings, service, *, check_only=False):
    if service in ("backup", "db"):
        settings.require_local_database()
    profile = PROFILES[settings.profile]
    if service == profile.application:
        return up(settings, check_only=check_only, service=service)
    compose = compose_command(settings)
    config = json.loads(
        subprocess.check_output([*compose, "config", "--format", "json"], text=True)
    )
    services = config["services"]
    if settings.manifest:
        check_deployment(
            config,
            settings.manifest,
            settings.profile,
            (profile.application, profile.web),
            "backup" in services,
            settings if service == "db" else None,
            only_service=service,
        )
    else:
        if service not in services:
            raise ConfigurationError(
                f"Prepared configuration does not include service {service}"
            )
        validate_runtime(config, settings, profile.application)
        selected = services[service]
        if not selected.get("image"):
            images = subprocess.check_output([*compose, "config", "--images", service], text=True).splitlines()
            if len(images) != 1:
                raise ConfigurationError(f"Unable to resolve the runtime image for {service}")
            selected = {**selected, "image": images[0]}
        # Development services can use locally built images; the database remains pinned.
        runtime_inventory({service: selected}, require_pinned=service == "db")
    if service == "backup":
        require_backup_dependencies(compose)
    if check_only:
        return
    subprocess.run(
        [
            *compose,
            "up",
            "-d",
            "--wait",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            service,
        ],
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("service")
    options = parser.parse_args()
    try:
        up_service(
            load_compose_settings(
                options.common_env_file, options.env_file, options.manifest
            ),
            options.service,
            check_only=options.check_only,
        )
    except (
        ConfigurationError,
        KeyError,
        ValueError,
        OSError,
        Rejected,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Service startup failed: {error}\n")


if __name__ == "__main__":
    main()
