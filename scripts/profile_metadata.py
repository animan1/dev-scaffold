"""Print the scaffold's profile selection contract without touching services."""

import argparse
import json

from dataclasses import dataclass


@dataclass(frozen=True)
class ApplicationProfile:
    homepage_pattern: str
    application: str
    web: str
    media_probe: str | None = None


PROFILES = {
    "react-vite": ApplicationProfile(r'dev-scaffold|id="root"', "backend", "nginx"),
    "server-rendered-django": ApplicationProfile("<main", "app", "web", "/media/release-smoketest.txt"),
}
APPLICATIONS = tuple(PROFILES)
BACKUPS = ("none", "immutable-backup")


def ephemeral_compose_files(application, backup, host_ingress):
    if application == "react-vite":
        files = [
            "deploy/docker-compose.prod.yml",
            "deploy/docker-compose.release.yml",
            "deploy/docker-compose.host-ingress.yml" if host_ingress else "deploy/docker-compose.ephemeral.yml",
        ]
    else:
        files = ["profiles/server-rendered-django/release.compose.yml"]
        if not host_ingress:
            files.append("profiles/server-rendered-django/standalone.compose.yml")
    if backup == "immutable-backup":
        files.extend(
            f"profiles/immutable-backup/{name}.yml" for name in ("compose", "publication.compose", "monitor.compose")
        )
    return files


def metadata(application, backup, applications, backups):
    if application not in APPLICATIONS or backup not in BACKUPS:
        raise ValueError("unknown selected scaffold profile")
    if not applications or any(name not in APPLICATIONS for name in applications):
        raise ValueError("unknown or empty application validation matrix")
    if any(name not in BACKUPS for name in backups):
        raise ValueError("unknown backup validation profile")
    return {
        "selected": {"application": application, "backup": backup},
        "validation": {"application": applications, "backup": backups},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application", required=True)
    parser.add_argument("--backup", required=True)
    parser.add_argument("--applications", nargs="+", required=True)
    parser.add_argument("--backups", nargs="*", default=[])
    options = parser.parse_args()
    try:
        result = metadata(
            options.application, options.backup, options.applications, options.backups
        )
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
