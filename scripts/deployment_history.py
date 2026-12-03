"""Record production startup attempts outside the checkout."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from release_bundle import Rejected, manifest_values
from validate_prod_config import ConfigurationError, deployment_state_path


def deploy(directory, manifest, compose_project, command):
    values = manifest_values(manifest)
    now = time.time_ns()
    entry = {
        "revision": values["RELEASE_REVISION"],
        "images": {
            "backend": values["RELEASE_BACKEND_IMAGE"],
            "web": values["RELEASE_WEB_IMAGE"],
        },
        "compose_project": compose_project,
        "outcome": "pending",
        "recorded_at": datetime.fromtimestamp(now / 1_000_000_000).astimezone().isoformat(),
    }
    entries = directory / "deployments"
    entries.mkdir(mode=0o700, exist_ok=True)
    destination = entries / f"{now}-{uuid4().hex}.json"
    write_entry(destination, entry)
    try:
        result = subprocess.run(command, check=False)
    except OSError:
        entry["outcome"] = "failed"
        write_entry(destination, entry)
        raise
    entry["outcome"] = "failed" if result.returncode else "succeeded"
    write_entry(destination, entry)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def write_entry(destination, entry):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(entry, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state")
    parser.add_argument("project")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--compose-project")
    parser.add_argument("--deploy", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    try:
        directory = deployment_state_path(options.state, options.project)
        if options.deploy:
            if not (options.manifest and options.compose_project):
                parser.error("--deploy requires --manifest and --compose-project")
            return deploy(directory, options.manifest, options.compose_project, options.deploy)
        else:
            for entry in sorted((directory / "deployments").glob("*.json")):
                print(entry.read_text().rstrip())
    except (ConfigurationError, KeyError, OSError, Rejected) as error:
        parser.exit(1, f"Production history: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
