"""Prepare local backup storage and its private Compose inputs."""

import os
import secrets
import subprocess
import sys
from pathlib import Path

from validate_prod_config import ConfigurationError, prepare_backup_path


def prepare(repository, configuration, status):
    paths = [Path(value).absolute() for value in (repository, configuration, status)]
    root = Path.cwd() / ".local"
    if any(not path.is_relative_to(root) or path.resolve() != path for path in paths):
        raise ValueError("Backup paths must stay inside this checkout's .local directory")
    repository, configuration, status = paths
    repository.mkdir(mode=0o700, parents=True, exist_ok=True)
    status.mkdir(mode=0o700, exist_ok=True)
    if configuration.exists():
        return
    previous = repository.with_suffix(".password")
    if previous.is_file() and not previous.is_symlink():
        password = previous.read_text().strip()
        if not password or any(
            not (character.isalnum() or character in "-_") for character in password
        ):
            raise ValueError("Invalid existing backup password file")
    elif any(repository.iterdir()):
        raise ValueError("Restore the private backup configuration for the existing repository")
    else:
        password = secrets.token_urlsafe(32)
    descriptor = os.open(configuration, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(f"DEV_BACKUP_PASSWORD={password}\n")


if __name__ == "__main__":
    try:
        if sys.argv[1:]:
            prepare(*sys.argv[1:])
        else:
            prepare_backup_path()
    except ConfigurationError as error:
        sys.exit(str(error))
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt) as error:
        if not sys.argv[1:]:
            sys.exit("Host backup group preparation requires administrator privileges")
        sys.exit(f"Backup preparation failed: {error}")
    except ValueError as error:
        sys.exit(f"Backup preparation failed: {error}")
