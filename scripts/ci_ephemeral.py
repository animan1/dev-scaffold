"""Exercise the recorded release in both ephemeral ingress modes."""

import argparse
import signal
import subprocess
from pathlib import Path

from lifecycle_config import load_compose_settings


def exercise(make, common, private):
    try:
        settings = load_compose_settings(common, private)
        profiles = (
            f"--profile {settings.profile} --backup-profile {settings.backup_profile}"
        )
        for ingress in (0, 1):
            subprocess.run(
                [
                    make,
                    "prepare-ephemeral",
                    f"EXTRA_ARGS={profiles} --host-ingress {ingress}",
                ],
                check=True,
            )
            subprocess.run([make, "up-ephemeral"], check=True)
            if not ingress:
                subprocess.run([make, "integration-test-ephemeral"], check=True)
            subprocess.run([make, "verify-ephemeral"], check=True)
            if not ingress:
                subprocess.run([make, "down-ephemeral"], check=True)
    finally:
        cleanup = subprocess.run(
            [make, "rm-ephemeral", "CONFIRM=containers volumes deployment-state"],
            check=False,
        )
    return cleanup.returncode


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("make")
    parser.add_argument("--common-env-file", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    options = parser.parse_args()
    signal.signal(signal.SIGTERM, terminate)
    try:
        return exercise(options.make, options.common_env_file, options.env_file)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Ephemeral validation failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
