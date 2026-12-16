"""Generate the configuration for the disposable release environment."""

import argparse
import os
import subprocess
from pathlib import Path

from lifecycle_config import require_input, require_port, write_inputs
from validate_prod_config import ConfigurationError, prepare_local_tls


def prepare(env_file, inputs):
    path = env_file.absolute()
    publication = path.parent / "publication"
    certs = path.parent / "certs"
    host = inputs["HOST_INGRESS_HOST"]
    ingress = inputs["HOST_INGRESS"]
    if ingress not in ("0", "1"):
        raise ValueError("HOST_INGRESS must be 0 or 1")
    values = {
        "VERIFY_ROUTE": "origin",
        "HOST_INGRESS": ingress,
        "HOST_INGRESS_HOST": host,
        "HTTP_PORT": require_port(inputs["HTTP_PORT"], "HTTP_PORT"),
        "HTTPS_PORT": require_port(inputs["HTTPS_PORT"], "HTTPS_PORT"),
        "HTTPS_CA": certs / "server.crt",
        "COMPOSE_PROJECT_NAME": inputs["COMPOSE_PROJECT_NAME"],
        "RELEASE_FILE": inputs["RELEASE_FILE"],
        "DJANGO_SECRET_KEY": "release-ci-only-abcdefghijklmnopqrstuvwxyz-0123456789-ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        "DJANGO_ALLOWED_HOSTS": f"localhost,127.0.0.1,{host}",
        "DJANGO_CSRF_TRUSTED_ORIGINS": f"https://{host}",
        "POSTGRES_USER": "app",
        "POSTGRES_PASSWORD": "release-ci-only",
        "POSTGRES_DB": "app",
        "DATABASE_URL": "postgresql://app:release-ci-only@db:5432/app",
        "BACKUP_PASSWORD": "ephemeral-only",
        "BACKUP_PUBLICATION_PATH": publication,
        "BACKUP_RUNTIME_GID": os.getgid(),
    }
    publication.mkdir(parents=True, exist_ok=True)
    publication.chmod(0o2770)
    prepare_local_tls(host, generate=True, fix=True, directory=certs, days=1, renew_before=3600)
    write_inputs(path, values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("env_file", type=Path)
    options = parser.parse_args()
    try:
        inputs = {
            key: require_input(os.environ, key, "process environment")
            for key in (
                "HOST_INGRESS", "HOST_INGRESS_HOST", "HTTP_PORT", "HTTPS_PORT",
                "COMPOSE_PROJECT_NAME", "RELEASE_FILE",
            )
        }
        prepare(options.env_file, inputs)
    except (ConfigurationError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Ephemeral preparation failed: {error}\n")


if __name__ == "__main__":
    main()
