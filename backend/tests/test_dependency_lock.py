from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("failure", ["", "registry", "pnpm"])
def test_dependency_refresh_keeps_declared_versions_and_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  buildx) test "$FAILURE" != registry || exit 1; printf \'{"digest":"%s"}\\n\' "$DIGEST" ;;\n'
        '  run) case "$*" in\n'
        '    *"--entrypoint /usr/local/bin/uv "*) echo updated > backend/uv.lock ;;\n'
        '    *"--modules-dir=/tmp/deps-lock-node-modules"*)\n'
        '      echo updated > frontend/pnpm-lock.yaml; test "$FAILURE" != pnpm ;;\n'
        "    *) exit 2 ;;\n"
        "  esac ;;\n"
        "  *) exit 2 ;;\n"
        "esac\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("FAILURE", failure)
    digest = "sha256:" + "a" * 64
    monkeypatch.setenv("DIGEST", digest)

    declarations = tmp_path / "images"
    original = "UV_IMAGE ?= test/uv:0.8\nARG NODE_IMAGE=node:20\n  image: postgres:16\n"
    declarations.write_text(original)
    locks = [tmp_path / "backend/uv.lock", tmp_path / "frontend/pnpm-lock.yaml"]
    for path in locks:
        path.parent.mkdir()
        path.write_text("original\n")

    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/lock_dependencies.py"),
            "--python-project",
            "backend",
            "--frontend",
            "frontend",
            str(declarations),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert (result.returncode != 0) == bool(failure), result.stderr
    if failure:
        assert declarations.read_text() == original
        assert all(path.read_text() == "original\n" for path in locks)
    else:
        assert declarations.read_text() == "".join(
            f"{line}@{digest}\n" for line in original.splitlines()
        )
        assert all(path.read_text() == "updated\n" for path in locks)
