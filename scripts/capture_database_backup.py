"""Run the shared backup worker using the running application's database backend."""

import json
import os
import subprocess
import sys
import tempfile

from release_bundle import Rejected, image_id, release_identity, revision


def capture(service, workdir, worker, run_command, compose):
    containers = subprocess.check_output(
        [*compose, "ps", "--status", "running", "--quiet", service], text=True
    ).split()
    if len(containers) != 1:
        raise ValueError("run make up-dev to start one application container")
    image = subprocess.check_output(
        ["docker", "container", "inspect", "--format", "{{.Image}}", containers[0]], text=True
    ).strip()
    commit = revision(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip())
    manage = [
        *compose,
        "exec",
        "-T",
        service,
        "uv",
        "run",
        "--project",
        workdir,
        "--no-sync",
        "python",
        "-m",
        "app.manage",
    ]
    settings = subprocess.check_output(
        [
            *manage,
            "shell",
            "-c",
            "import json; from django.db import connection; "
            "print(json.dumps([connection.vendor, connection.settings_dict], default=str))",
        ],
        text=True,
    )
    backend, database = json.loads(settings.splitlines()[-1])
    run = [
        *compose,
        *run_command,
        "-T",
        "-e",
        f"BACKUP_DATABASE_BACKEND={backend}",
        "-e",
        f"BACKUP_RELEASE_REVISION={commit}",
        "-e",
        f"BACKUP_RELEASE_IDENTITY={release_identity({'backend': image_id(image)})}",
    ]
    if (
        backend == "postgresql"
        and database["HOST"] == "db"
        and str(database["PORT"]) in ("", "5432")
    ):
        credentials = {
            "POSTGRES_DB": database["NAME"],
            "POSTGRES_USER": database["USER"],
            "POSTGRES_PASSWORD": database["PASSWORD"],
        }
        for name in credentials:
            run.extend(["-e", name])
        subprocess.run([*run, worker, "once"], env=os.environ | credentials, check=True)
    elif backend == "sqlite":
        with tempfile.TemporaryFile() as dump:
            subprocess.run([*manage, "dumpdata"], stdout=dump, check=True)
            dump.seek(0)
            subprocess.run(
                [*run, "-e", "BACKUP_FILENAME=database.json", worker, "once"],
                stdin=dump,
                check=True,
            )
    else:
        raise ValueError("Configure SQLite or the same project's PostgreSQL service")


if __name__ == "__main__":
    try:
        separator = sys.argv.index("--")
        capture(*sys.argv[1:4], sys.argv[4:separator], sys.argv[separator + 1 :])
    except (OSError, IndexError, KeyError, subprocess.CalledProcessError):
        sys.exit("Database backup failed. Check that the configured application is running.")
    except (Rejected, ValueError) as error:
        sys.exit(f"Database backup failed: {error}")
