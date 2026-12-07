"""Prepare the recorded images and evidence for an exact committed revision."""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from check_release_images import engine_platform, inspect_recorded_image, release_references
from deployment_history import validate_release_evidence
from pull_runtime_images import prepare
from release_bundle import Rejected, manifest_values, require, revision
from validate_prod_config import ConfigurationError, deployment_state_path, verify_deployment_state

CHECKS = ("source-check", "image-check", "integration-check", "runtime-check")
UNUSABLE_RELEASE = (OSError, Rejected, ValueError, KeyError, subprocess.CalledProcessError)


def output(*command):
    return subprocess.check_output(command, text=True).strip()


def api(path):
    return json.loads(output("gh", "api", path))


def release_repository():
    repo = output("gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    require(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo), "invalid release repository")
    return repo


def successful_run(repo, commit=None):
    sha_filter = f"&head_sha={commit}" if commit else ""
    runs = api(
        f"repos/{repo}/actions/workflows/ci.yml/runs?branch=main&event=push&status=success{sha_filter}&per_page=1"
    )["workflow_runs"]
    require(runs, f"no successful main release{' for ' + commit if commit else ''}")
    return runs[0]


def validate_run(run, commit):
    require(
        run["head_sha"] == commit
        and run["head_branch"] == "main"
        and run["event"] == "push"
        and run["status"] == "completed"
        and run["conclusion"] == "success",
        "selected run does not match the requested successful main release",
    )


def fetch_publication(stage, commit, platform):
    repo = release_repository()
    actions = f"repos/{repo}/actions"
    run_id = os.environ.get("SCAFFOLD_DOWNLOAD_RUN_ID")
    if run_id:
        require(run_id.isdecimal(), "invalid release run ID")
        run = api(f"{actions}/runs/{run_id}")
    else:
        run = successful_run(repo, commit)
    validate_run(run, commit)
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


def download_latest(make):
    require(
        not output("git", "status", "--porcelain=v1"),
        "Commit changes before running make download-latest.",
    )
    run = successful_run(release_repository())
    commit = revision(run["head_sha"])
    validate_run(run, commit)
    if subprocess.run(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True
    ).returncode:
        subprocess.run(["git", "fetch", "origin", "main"], check=True)
    if output("git", "rev-parse", "HEAD") != commit:
        subprocess.run(["git", "switch", "--detach", commit], check=True)
    subprocess.run(
        [make, "download"],
        env={**os.environ, "SCAFFOLD_DOWNLOAD_RUN_ID": str(run["id"])},
        check=True,
    )


def check_release(manifest, options, platform, *, prefix=None):
    values = manifest_values(manifest)
    commit, references = release_references(values, options.profile, options.backup)
    require(commit == options.revision, "checkout changed during release download")
    if prefix:
        require(values["RELEASE_IMAGE_PREFIX"] == prefix, "release manifest repository mismatch")
        recorded = json.loads(manifest.with_name(f"{commit}-image-check.json").read_text())
        require(
            recorded.get("platform") == platform,
            f"published release requires matching {platform} evidence",
        )
        for role, reference in references.items():
            require(
                re.fullmatch(re.escape(f"{prefix}-{role}@sha256:") + r"[0-9a-f]{64}", reference),
                f"{role} image must pin the published repository by digest",
            )
    identities = {}
    for role, reference in references.items():
        try:
            identities[role] = inspect_recorded_image(reference, role, commit, platform)
        except subprocess.CalledProcessError:
            if not prefix:
                raise
            subprocess.run(["docker", "pull", "--platform", platform, reference], check=True)
            identities[role] = inspect_recorded_image(reference, role, commit, platform)
    validate_release_evidence(
        manifest, options.profile, commit, identities, platform, local=not prefix
    )


def stage_retained_release(stage, options):
    directory = deployment_state_path(options.state, options.project)
    if not directory.exists():
        return None
    verify_deployment_state(directory)
    for path in sorted((directory / "deployments").glob("*.json"), reverse=True):
        attempt = json.loads(path.read_text())
        previous = attempt.get("previous", {})
        if (
            attempt.get("compose_project") != options.compose_project
            or previous.get("revision") != options.revision
        ):
            continue
        artifacts = previous.get("artifacts", "")
        require(re.fullmatch(r"releases/[0-9a-f]{32}", artifacts), "invalid retained release path")
        retained = directory / artifacts
        stage.mkdir()
        manifest = stage / f"{options.revision}.env"
        shutil.copyfile(retained / "release.env", manifest)
        for check in CHECKS:
            shutil.copyfile(retained / f"{check}.json", stage / f"{options.revision}-{check}.json")
        return manifest
    return None


def select_release(work, options, platform):
    if not os.environ.get("SCAFFOLD_DOWNLOAD_RUN_ID"):
        try:
            check_release(options.manifest, options, platform)
            return None
        except UNUSABLE_RELEASE:
            pass
        try:
            retained = stage_retained_release(work / "retained", options)
            if retained:
                check_release(retained, options, platform)
                return retained
        except UNUSABLE_RELEASE:
            pass
    stage = work / "publication"
    prefix = fetch_publication(stage, options.revision, platform)
    manifest = stage / f"{options.revision}.env"
    check_release(manifest, options, platform, prefix=prefix)
    return manifest


def download(options):
    commit = revision(options.revision)
    require(
        output("git", "rev-parse", "--verify", "HEAD") == commit,
        "release revision does not match HEAD. Check out the intended revision and run make download.",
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
        selected = select_release(work, options, platform)
        prepare(work, options.files, platform)
        if selected:
            for check in CHECKS:
                name = f"{commit}-{check}.json"
                (selected.parent / name).replace(options.manifest.parent / name)
            selected.replace(options.manifest)
        print(f"Prepared release {commit} for {platform}: {options.manifest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latest", metavar="MAKE")
    parser.add_argument("revision", nargs="?")
    parser.add_argument("profile", nargs="?")
    parser.add_argument("manifest", nargs="?", type=Path)
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--state")
    parser.add_argument("--project")
    parser.add_argument("--compose-project")
    parser.add_argument("files", nargs="*", type=Path)
    try:
        options = parser.parse_intermixed_args()
        if options.latest:
            download_latest(options.latest)
        elif all(
            (
                options.revision,
                options.profile,
                options.manifest,
                options.files,
                options.state,
                options.project,
                options.compose_project,
            )
        ):
            download(options)
        else:
            parser.error("provide a revision, profile, manifest and Compose files")
    except (*UNUSABLE_RELEASE, ConfigurationError) as error:
        parser.exit(1, f"Release download failed: {error}\n")


if __name__ == "__main__":
    main()
