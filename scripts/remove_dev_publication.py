"""Remove the configured development Restic publication repository."""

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


def remove_publication(dev_env, prod_env, project):
    if "BACKUP_PUBLICATION_PATH" in os.environ:
        raise ConfigurationError(
            "Unset the BACKUP_PUBLICATION_PATH override before removing published backups"
        )
    values = read_prod_inputs(dev_env) if dev_env.exists() else {}
    value = values.get("BACKUP_PUBLICATION_PATH", "")
    if not value:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
            raise ConfigurationError("Invalid development project name")
        value = str(Path.home() / ".local/share" / project / "backups-publication")
    validate_backup_path(value, "BACKUP_PUBLICATION_PATH")
    path = Path(value)
    if path.is_symlink():
        raise ConfigurationError(
            "The development publication path must not be a symlink"
        )
    path = path.resolve()
    protected = [Path.cwd(), Path.home()]
    if prod_env.is_file():
        production = read_prod_inputs(prod_env).get("BACKUP_PUBLICATION_PATH")
        if production:
            production = Path(production).resolve()
            protected.append(production)
            if path.is_relative_to(production):
                raise ConfigurationError(
                    "The development publication overlaps production storage"
                )
    if any(directory.resolve().is_relative_to(path) for directory in protected):
        raise ConfigurationError(
            "The development publication path contains a protected directory"
        )
    if not path.exists():
        return
    if path.is_dir() and not any(path.iterdir()):
        path.rmdir()
        return
    if not (path / "config").is_file() or not (path / "snapshots").is_dir():
        raise ConfigurationError(
            "The development publication path is not a Restic repository"
        )
    shutil.rmtree(path)
    print(f"Removed development publication repository: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dev_env", type=Path)
    parser.add_argument("prod_env", type=Path)
    parser.add_argument("project")
    options = parser.parse_args()
    try:
        remove_publication(options.dev_env, options.prod_env, options.project)
    except (ConfigurationError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
