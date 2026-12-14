"""Remove an environment's configured Restic publication repository."""

import argparse
import os
import re
import shutil
from pathlib import Path

from validate_prod_config import (
    ConfigurationError,
    read_prod_inputs,
    validate_backup_path,
)


def remove_publication(env_file, other_env, project, *, environment="dev"):
    if "BACKUP_PUBLICATION_PATH" in os.environ:
        raise ConfigurationError(
            "Unset the BACKUP_PUBLICATION_PATH override before removing published backups"
        )
    values = read_prod_inputs(env_file) if env_file.exists() else {}
    value = values.get("BACKUP_PUBLICATION_PATH", "")
    if not value:
        if environment == "prod":
            raise ConfigurationError(
                "Set BACKUP_PUBLICATION_PATH in the production env file"
            )
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
            raise ConfigurationError("Invalid development project name")
        value = str(Path.home() / ".local/share" / project / "backups-publication")
    validate_backup_path(value, "BACKUP_PUBLICATION_PATH")
    path = Path(value)
    if path.is_symlink():
        raise ConfigurationError("The publication path must not be a symlink")
    path = path.resolve()
    protected = [Path.cwd(), Path.home()]
    if other_env.is_file():
        other = read_prod_inputs(other_env).get("BACKUP_PUBLICATION_PATH")
        if other:
            other = Path(other).resolve()
            protected.append(other)
            if path.is_relative_to(other):
                raise ConfigurationError(
                    "The publication path overlaps the other environment's storage"
                )
    if any(directory.resolve().is_relative_to(path) for directory in protected):
        raise ConfigurationError("The publication path contains a protected directory")
    if not path.exists():
        return
    if path.is_dir() and not any(path.iterdir()):
        path.rmdir()
        return
    if not (path / "config").is_file() or not (path / "snapshots").is_dir():
        raise ConfigurationError("The publication path is not a Restic repository")
    shutil.rmtree(path)
    print(f"Removed {environment} publication repository: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("environment", choices=("dev", "prod"))
    parser.add_argument("env_file", type=Path)
    parser.add_argument("other_env", type=Path)
    parser.add_argument("project")
    options = parser.parse_args()
    try:
        remove_publication(
            options.env_file,
            options.other_env,
            options.project,
            environment=options.environment,
        )
    except (ConfigurationError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
