"""Generate the configuration for the disposable release environment."""

import argparse
import os
import subprocess
from pathlib import Path
from urllib.parse import quote

from lifecycle_config import read_inputs, require_input, require_port, write_inputs
from validate_prod_config import ConfigurationError, prepare_local_tls


def prepare(env_file, inputs, fixture):
    path = env_file.absolute()
    publication = path.parent / "publication"
    certs = path.parent / "certs"
    host = inputs["HOST_INGRESS_HOST"]
    ingress = inputs["HOST_INGRESS"]
    if ingress not in ("0", "1"):
        raise ValueError("HOST_INGRESS must be 0 or 1")
    user, password, database = (
        quote(fixture[key], safe="") for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    )
    values = {
        **fixture,
        "HOST_INGRESS": ingress,
        "HOST_INGRESS_HOST": host,
        "HTTP_PORT": require_port(inputs["HTTP_PORT"], "HTTP_PORT"),
        "HTTPS_PORT": require_port(inputs["HTTPS_PORT"], "HTTPS_PORT"),
        "HTTPS_CA": certs / "server.crt",
        "COMPOSE_PROJECT_NAME": inputs["COMPOSE_PROJECT_NAME"],
        "RELEASE_FILE": inputs["RELEASE_FILE"],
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
    parser.add_argument("example_env_file", type=Path)
    parser.add_argument("input_env_file", type=Path)
    parser.add_argument("env_file", type=Path)
    options = parser.parse_args()
    try:
        fixture_keys = (
            "VERIFY_ROUTE", "DJANGO_SECRET_KEY", "POSTGRES_USER", "POSTGRES_PASSWORD",
            "POSTGRES_DB", "BACKUP_PASSWORD",
        )
        fixture_values = read_inputs(options.example_env_file, fixture_keys)
        fixture = {
            key: require_input(fixture_values, key, options.example_env_file) for key in fixture_keys
        }
        keys = (
            "HOST_INGRESS", "HOST_INGRESS_HOST", "HTTP_PORT", "HTTPS_PORT",
            "COMPOSE_PROJECT_NAME", "RELEASE_FILE",
        )
        values = read_inputs(options.input_env_file, keys)
        inputs = {
            key: require_input(values, key, options.input_env_file) for key in keys
        }
        prepare(options.env_file, inputs, fixture)
    except (ConfigurationError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Ephemeral preparation failed: {error}\n")


if __name__ == "__main__":
    main()
