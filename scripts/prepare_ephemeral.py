"""Generate the configuration for the disposable release environment."""

import argparse
import os
import subprocess
from pathlib import Path

from lifecycle_config import require_port, write_inputs
from validate_prod_config import ConfigurationError, prepare_local_tls


def prepare(options):
    path = options.env_file.absolute()
    publication = path.parent / "publication"
    certs = path.parent / "certs"
    host = options.host
    values = {
        "VERIFY_ROUTE": "origin",
        "HOST_INGRESS": options.ingress,
        "HOST_INGRESS_HOST": host,
        "HTTP_PORT": require_port(options.http_port, "HTTP_PORT"),
        "HTTPS_PORT": require_port(options.https_port, "HTTPS_PORT"),
        "HTTPS_CA": certs / "server.crt",
        "COMPOSE_PROJECT_NAME": options.project,
        "RELEASE_FILE": options.release,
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
    parser.add_argument("--ingress", choices=("0", "1"), required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--http-port", required=True)
    parser.add_argument("--https-port", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--release", required=True)
    try:
        prepare(parser.parse_args())
    except (ConfigurationError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Ephemeral preparation failed: {error}\n")


if __name__ == "__main__":
    main()
