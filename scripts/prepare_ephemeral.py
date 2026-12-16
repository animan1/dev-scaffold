"""Generate the configuration for the disposable release environment."""

import argparse
import os
import subprocess
from pathlib import Path
from urllib.parse import quote

from compose_files import compose_files
from lifecycle_config import load_ephemeral_inputs, require_input, require_port, write_inputs
from profile_metadata import APPLICATIONS, BACKUPS
from validate_prod_config import ConfigurationError, prepare_local_tls


def prepare(env_file, inputs, release_file, profile, backup_profile):
    path = env_file.absolute()
    publication = path.parent / "publication"
    certs = path.parent / "certs"
    host = inputs["HOST_INGRESS_HOST"]
    ingress = inputs["HOST_INGRESS"]
    if ingress not in ("0", "1"):
        raise ValueError("HOST_INGRESS must be 0 or 1")
    user, password, database = (
        quote(inputs[key], safe="") for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    )
    files = compose_files(profile, backup_profile, host_ingress=ingress == "1", loopback=True)
    http_port = require_port(inputs["HTTP_PORT"], "HTTP_PORT")
    https_port = require_port(inputs["HTTPS_PORT"], "HTTPS_PORT")
    values = {
        **inputs,
        "HTTP_PORT": http_port,
        "HTTPS_PORT": https_port,
        "HOST_INGRESS_PORT": http_port,
        "PROD_HTTPS_PORT": https_port,
        "INGRESS_CERTS_PATH": certs,
        "PROD_ENV_FILE": path,
        "COMPOSE_FILE": os.pathsep.join(str(Path(name).absolute()) for name in files),
        "HTTPS_CA": certs / "server.crt",
        "COMPOSE_PROJECT_NAME": inputs["COMPOSE_PROJECT_NAME"],
        "RELEASE_FILE": release_file,
        "DJANGO_ALLOWED_HOSTS": f"localhost,127.0.0.1,{host}",
        "DJANGO_CSRF_TRUSTED_ORIGINS": f"https://{host}",
        "DATABASE_URL": f"postgresql://{user}:{password}@db:5432/{database}",
        "BACKUP_PUBLICATION_PATH": publication,
        "BACKUP_RUNTIME_GID": os.getgid(),
    }
    publication.mkdir(parents=True, exist_ok=True)
    publication.chmod(0o2770)
    prepare_local_tls(host, generate=True, fix=True, directory=certs, days=1, renew_before=3600)
    write_inputs(path, values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("common_env_file", type=Path)
    parser.add_argument("example_env_file", type=Path)
    parser.add_argument("ingress_env_file")
    parser.add_argument("release_file", type=Path)
    parser.add_argument("env_file", type=Path)
    parser.add_argument("--profile", required=True, choices=APPLICATIONS)
    parser.add_argument("--backup-profile", required=True, choices=BACKUPS)
    options = parser.parse_args()
    try:
        values = load_ephemeral_inputs(
            options.common_env_file, options.example_env_file, options.ingress_env_file
        )
        keys = (
            "HOST_INGRESS", "HOST_INGRESS_HOST", "HTTP_PORT", "HTTPS_PORT",
            "COMPOSE_PROJECT_NAME", "VERIFY_ROUTE", "DJANGO_SECRET_KEY",
            "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "BACKUP_PASSWORD",
        )
        inputs = {
            key: require_input(values, key, options.common_env_file, options.example_env_file)
            for key in keys
        }
        prepare(options.env_file, inputs, options.release_file, options.profile, options.backup_profile)
    except (ConfigurationError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Ephemeral preparation failed: {error}\n")


if __name__ == "__main__":
    main()
