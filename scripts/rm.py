"""Remove environment resources according to the cleanup contract."""

import argparse
import os
import shutil
import subprocess
from pathlib import Path

from deployment_history import remove_prepared_environment
from down import down
from lifecycle_config import load_compose_settings, load_inputs
from release_bundle import Rejected
from validate_prod_config import ConfigurationError


ITEMS = (
    "containers",
    "volumes",
    "env",
    "sqlite",
    "legacy-backups",
    "caches",
    "deployment-state",
    "release-records",
)
SUGGESTED_ITEMS = {
    "dev": " ".join((*ITEMS, "backups")),
    "prod": "containers deployment-state release-records",
    "ephemeral": "containers volumes deployment-state backups",
}
COMMAND_CONTRACT = "https://github.com/animan1/dev-scaffold/blob/main/docs/makefile-design.md#command-results"


def cleanup_selections(environment, confirm):
    selections = set(confirm.split())
    allowed = (*ITEMS, "backups") if environment != "prod" else ITEMS
    if not selections or selections.difference(allowed):
        raise ValueError(
            f'Run make rm-{environment} CONFIRM="{SUGGESTED_ITEMS[environment]}" or list only the items to remove.\n'
            f"See {COMMAND_CONTRACT} for the full list."
        )
    if "volumes" in selections and "containers" not in selections:
        raise ValueError("Include containers in CONFIRM when removing volumes.")
    return selections


def backup_repositories(settings, prod_env):
    paths = ("BACKUP_LOCAL_PATH", "BACKUP_PUBLICATION_PATH")
    values = load_inputs(settings.common, settings.private, (*paths, "BACKUP_REPOSITORY", "BACKUP_PUBLICATION_REPOSITORY"))
    prod = load_inputs(settings.common, prod_env, paths)
    protected = [Path(prod[key]).resolve() for key in paths if prod.get(key)]
    repositories = []
    for key, variable, mount in (
        ("BACKUP_LOCAL_PATH", "BACKUP_REPOSITORY", "/backups"),
        ("BACKUP_PUBLICATION_PATH", "BACKUP_PUBLICATION_REPOSITORY", "/publication"),
    ):
        if not values.get(key):
            continue
        root = Path(values[key])
        relative = Path(values.get(variable, mount)).relative_to(mount)
        path = root / relative
        if not root.is_absolute() or path.is_symlink() or path.resolve() == Path("/") or ".." in relative.parts:
            raise ValueError(f"Unsafe backup path: {path}")
        path = path.resolve()
        if any(path == other or path in other.parents or other in path.parents for other in protected):
            raise ValueError(f"Backup overlaps production storage: {path}")
        if path.exists() and any(path.iterdir()):
            if not (path / "config").is_file() or not (path / "keys").is_dir():
                raise ValueError(f"Expected a restic repository at {path}")
            repositories.append(path)
    return repositories


def cleanup(settings, selections, environment, prod_env):
    repositories = backup_repositories(settings, prod_env) if "backups" in selections else []
    if selections.intersection({"volumes", "deployment-state", "release-records"}):
        remove_prepared_environment(settings, selections)
    elif "containers" in selections:
        down(settings)
    for repository in repositories:
        for name in ("data", "index", "keys", "locks", "snapshots", "config"):
            item = repository / name
            if item.is_symlink() or item.is_file():
                item.unlink()
            elif item.is_dir():
                shutil.rmtree(item)
    if "caches" in selections and settings.profile == "react-vite":
        command = [
            "rm",
            "-rf",
            "--",
            str(Path("frontend/node_modules").absolute()),
            str(Path("frontend/coverage").absolute()),
        ]
        if subprocess.run(command, check=False).returncode:
            subprocess.run(["sudo", "--", *command], check=True)
    if environment == "dev" and "sqlite" in selections and settings.sqlite_path:
        for suffix in ("", "-journal", "-wal", "-shm"):
            Path(f"{settings.sqlite_path}{suffix}").unlink(missing_ok=True)
    if "legacy-backups" in selections and not Path(".local").is_symlink():
        subprocess.run(
            [
                "rm",
                "-rf",
                "--",
                f".local/backups-{environment}",
                f".local/backups-{environment}.password",
                f".local/recovery-{environment}.env",
            ],
            check=True,
        )
    default_env = Path(
        ".tmp/ephemeral.env"
        if environment == "ephemeral"
        else f"deploy/.env.{environment}"
    )
    if (
        "env" in selections
        and settings.private is not None
        and os.path.abspath(settings.private) == os.path.abspath(default_env)
    ):
        default_env.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--confirm", required=True)
    parser.add_argument("--prod-env-file", type=Path, required=True)
    parser.add_argument("environment", choices=("dev", "prod", "ephemeral"))
    options = parser.parse_args()
    try:
        selections = cleanup_selections(options.environment, options.confirm)
        private = Path(options.env_file) if options.env_file else None
        if options.environment == "ephemeral" and (
            private is None or not private.is_file()
        ):
            selections.difference_update({"containers", "volumes", "deployment-state", "backups"})
            if not selections:
                return
        cleanup(
            load_compose_settings(options.common_env_file, private),
            selections,
            options.environment,
            options.prod_env_file,
        )
    except (
        ConfigurationError,
        KeyError,
        OSError,
        Rejected,
        ValueError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"Environment cleanup failed: {error}\n")


if __name__ == "__main__":
    main()
