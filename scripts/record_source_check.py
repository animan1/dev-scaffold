"""Run source checks and record a successful check of a committed revision."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import datetime, timezone


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def source_state(diff_base):
    head = git("rev-parse", "HEAD")
    base = git(
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{diff_base or 'origin/main'}^{{commit}}",
    )
    dirty = bool(git("status", "--porcelain=v1", "--untracked-files=all"))
    return head, base, dirty


def check(profile, diff_base, make, targets):
    # GNU Make invokes recursive recipes even for dry-run, touch, and query modes.
    flags = os.environ.get("MAKEFLAGS", "").split()
    short_flags = flags[0] if flags and flags[0].isalpha() else ""
    if any(flag in short_flags for flag in "nqt"):
        for target in targets:
            subprocess.run([make, target], check=True, close_fds=False)
        return

    head, base, dirty = source_state(diff_base)
    record = Path(".local/checks") / profile / f"{head}.json"
    record.unlink(missing_ok=True)
    for target in targets:
        subprocess.run([make, target], check=True, close_fds=False)
    if dirty or source_state(diff_base) != (head, base, False):
        print(
            "Source checks passed without release evidence. Check a clean, unchanged checkout to record evidence."
        )
        return

    record.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=record.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "source": "source-checks",
                    "revision": head,
                    "profile": profile,
                    "diff_base": base,
                    "targets": targets,
                    "passed_at": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
            )
            + "\n"
        )
        temporary.replace(record)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Recorded source validation in {record}")


if __name__ == "__main__":
    try:
        check(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:])
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
