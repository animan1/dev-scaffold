"""Record a completed ephemeral check against the actual running image IDs."""

import argparse
import subprocess
from pathlib import Path
from time import time
from types import SimpleNamespace

from check_release_images import recorded_images
from release_bundle import Rejected, image_id, write_json_atomic


def record(options):
    revision, references = recorded_images(options)
    if not options.containers.split():
        raise Rejected("no running ephemeral application containers")
    rows = subprocess.check_output(
        [
            "docker",
            "container",
            "inspect",
            "--format",
            '{{index .Config.Labels "com.docker.compose.project"}} '
            '{{index .Config.Labels "com.docker.compose.service"}} {{.Image}}',
            *options.containers.split(),
        ],
        text=True,
    )
    services = {}
    for row in rows.splitlines():
        project, service, identity = row.split()
        if project != options.project or service in services:
            raise Rejected("unexpected ephemeral container identity")
        services[service] = image_id(identity)
    image_ids = {}
    for role, service in (("backend", options.backend), ("web", options.web)):
        reference = references[role]
        expected = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", reference], text=True
        ).strip()
        if services.get(service) != image_id(expected):
            raise Rejected(f"{service} did not run its recorded release image")
        image_ids[role] = expected
    path = options.manifest.with_suffix(f".{options.check}.json")
    write_json_atomic(
        path,
        {
            "revision": revision,
            "profile": options.profile,
            "project": options.project,
            "host_ingress": options.host_ingress == "1",
            "image_ids": image_ids,
            "passed_at": time(),
        },
    )
    print(f"Recorded ephemeral validation in {path}")


def record_running(settings, profile, check):
    project = settings.project
    containers = "\n".join(
        subprocess.check_output(
            [
                "docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
                "--filter", f"label=com.docker.compose.service={service}",
            ],
            text=True,
        )
        for service in (profile.application, profile.web)
    )
    record(SimpleNamespace(
        manifest=settings.manifest, profile=settings.profile, project=project,
        backend=profile.application, web=profile.web, check=check,
        host_ingress=str(int(settings.host_ingress)), containers=containers, require_backup=False,
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("profile")
    parser.add_argument("project")
    parser.add_argument("host_ingress", choices=("0", "1"))
    parser.add_argument("backend")
    parser.add_argument("web")
    parser.add_argument("check", choices=("integration-check", "runtime-check"))
    parser.add_argument("containers")
    parser.set_defaults(require_backup=False)
    try:
        record(parser.parse_args())
    except (OSError, Rejected, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Ephemeral evidence: {error}\n")


if __name__ == "__main__":
    main()
