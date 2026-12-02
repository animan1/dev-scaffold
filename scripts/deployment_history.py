"""Record successful production startups outside the checkout."""

import argparse
import json
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from release_bundle import Rejected, manifest_values
from validate_prod_config import ConfigurationError, deployment_state_path


def record(directory, manifest, compose_project):
    values = manifest_values(manifest)
    now = time.time_ns()
    entry = {
        "revision": values["RELEASE_REVISION"],
        "images": {
            "backend": values["RELEASE_BACKEND_IMAGE"],
            "web": values["RELEASE_WEB_IMAGE"],
        },
        "compose_project": compose_project,
        "outcome": "succeeded",
        "recorded_at": datetime.fromtimestamp(now / 1_000_000_000).astimezone().isoformat(),
    }
    entries = directory / "deployments"
    entries.mkdir(mode=0o700, exist_ok=True)
    destination = entries / f"{now}-{uuid4().hex}.json"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=entries, delete=False) as stream:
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
    parser.add_argument("--record", type=Path)
    parser.add_argument("--compose-project")
    options = parser.parse_args()
    try:
        directory = deployment_state_path(options.state, options.project)
        if options.record:
            record(directory, options.record, options.compose_project)
        else:
            for entry in sorted((directory / "deployments").glob("*.json")):
                print(entry.read_text().rstrip())
    except (ConfigurationError, KeyError, OSError, Rejected) as error:
        parser.exit(1, f"Production history: {error}\n")


if __name__ == "__main__":
    main()
