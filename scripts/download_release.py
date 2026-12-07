"""Prepare the recorded images and evidence for an exact committed revision."""

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

from check_release_images import engine_platform
from deployment_history import validate_release_evidence
from pull_runtime_images import ensure_image, prepare
from record_local_release import inspect_image
from release_bundle import Rejected, manifest_values, require, revision

CHECKS = ("source-check", "image-check", "integration-check", "runtime-check")


def output(*command):
    return subprocess.check_output(command, text=True).strip()


def api(path):
    return json.loads(output("gh", "api", path))


def fetch_publication(stage, commit, platform):
    repo = output("gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "invalid release repository")
    actions = f"repos/{repo}/actions"
    runs = api(
        f"{actions}/workflows/ci.yml/runs?branch=main&event=push&status=success&head_sha={commit}&per_page=1"
    )["workflow_runs"]
    require(runs, f"no successful main release for {commit}")
    run = runs[0]
    require(
        run["head_sha"] == commit
        and run["head_branch"] == "main"
        and run["event"] == "push"
        and run["status"] == "completed"
        and run["conclusion"] == "success",
        "selected run does not match the requested successful main release",
    )
    artifacts = api(f"{actions}/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
    names = {item["name"] for item in artifacts if not item["expired"]}
    arch = platform.split("/")[1]
    name = f"release-{commit}-{arch}"
    if name not in names and platform == "linux/amd64":
        name = f"release-{commit}"
    require(name in names, f"selected run has no unexpired {platform} artifact for {commit}")
    subprocess.run(
        [
            "gh",
            "run",
            "download",
            str(run["id"]),
            "--repo",
            repo,
            "--name",
            name,
            "--dir",
            str(stage),
        ],
        check=True,
    )
    return f"ghcr.io/{repo.lower()}"


def check_release(manifest, options, platform, *, prefix=None):
    values = manifest_values(manifest)
    require(values["RELEASE_REVISION"] == options.revision, "release manifest revision mismatch")
    require(values["SCAFFOLD_PROFILE"] == options.profile, "release manifest profile mismatch")
    roles = ("backend", "web", "backup") if options.backup else ("backend", "web")
    references = {role: values[f"RELEASE_{role.upper()}_IMAGE"] for role in roles}
    if prefix:
        require(values["RELEASE_IMAGE_PREFIX"] == prefix, "release manifest repository mismatch")
        recorded = json.loads(
            manifest.with_name(f"{options.revision}-image-check.json").read_text()
        )
        validate_release_evidence(
            manifest,
            options.profile,
            options.revision,
            recorded["image_ids"],
            platform,
            local=False,
        )
        for role, reference in references.items():
            require(
                re.fullmatch(re.escape(f"{prefix}-{role}@sha256:") + r"[0-9a-f]{64}", reference),
                f"{role} image must pin the published repository by digest",
            )
        for reference in references.values():
            ensure_image(reference, platform)
    identities = {
        role: inspect_image(reference, role, options.revision, platform, None)
        for role, reference in references.items()
    }
    for role, reference in references.items():
        if not prefix:
            require(
                reference == identities[role]
                or re.fullmatch(r"[a-zA-Z0-9_./:-]+@sha256:[0-9a-f]{64}", reference),
                f"{role} image is not pinned",
            )
    validate_release_evidence(
        manifest, options.profile, options.revision, identities, platform, local=not prefix
    )


def download(options):
    commit = revision(options.revision)
    require(
        output("git", "rev-parse", "--verify", f"{commit}^{{commit}}") == commit,
        "requested revision is not available in this checkout",
    )
    platform = engine_platform()
    require(platform in ("linux/amd64", "linux/arm64"), "unsupported Docker host platform")
    options.manifest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=options.manifest.parent) as temporary:
        work = Path(temporary)
        for file in options.files:
            require(
                not file.is_absolute() and ".." not in file.parts,
                "use repository-relative Compose files",
            )
            path = work / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(output("git", "show", f"{commit}:{file}") + "\n")
        try:
            check_release(options.manifest, options, platform)
        except (OSError, Rejected, ValueError, KeyError, subprocess.CalledProcessError):
            stage = work / "publication"
            prefix = fetch_publication(stage, commit, platform)
            manifest = stage / f"{commit}.env"
            check_release(manifest, options, platform, prefix=prefix)
            prepare(work, options.files, platform)
            for check in CHECKS:
                name = f"{commit}-{check}.json"
                (stage / name).replace(options.manifest.parent / name)
            manifest.replace(options.manifest)
        else:
            prepare(work, options.files, platform)
        print(f"Prepared release {commit} for {platform}: {options.manifest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    parser.add_argument("profile")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("files", nargs="+", type=Path)
    try:
        download(parser.parse_intermixed_args())
    except (OSError, Rejected, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Release download failed: {error}\n")


if __name__ == "__main__":
    main()
