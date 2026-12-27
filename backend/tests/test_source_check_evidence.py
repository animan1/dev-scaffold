from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("outcome", ["passed", "failed", "dirty", "changed", "dry-run"])
def test_make_check_records_only_successful_checks_of_unchanged_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    root = Path(os.environ.get("REPO_DIR", Path(__file__).resolve().parents[2]))
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".gitignore").write_text(".local/\n")
    (checkout / "source").write_text("committed\n")
    subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
    subprocess.run(["git", "add", ".gitignore", "source"], cwd=checkout, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "commit",
            "-qm",
            "source",
        ],
        cwd=checkout,
        check=True,
    )
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=checkout, text=True
    ).strip()
    record = checkout / f".local/checks/react-vite/{revision}.json"
    record.parent.mkdir(parents=True)
    record.write_text("previous record\n")
    if outcome == "dirty":
        (checkout / "source").write_text("uncommitted\n")
    submake = tmp_path / "submake"
    submake.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$1" >> "$GATE_LOG"\n'
        'if [ "$OUTCOME" = failed ] && [ "$1" = lint ]; then exit 23; fi\n'
        'if [ "$OUTCOME" = changed ]; then echo uncommitted > source; fi\n'
    )
    submake.chmod(0o755)
    log = tmp_path / "gates"
    monkeypatch.setenv("GATE_LOG", str(log))
    monkeypatch.setenv("OUTCOME", outcome)
    command = [
        "make",
        "-f",
        str(root / "Makefile"),
        f"MAKE={submake}",
        "DIFF_BASE=HEAD",
        "SCAFFOLD_PROFILE=react-vite",
        "check",
    ]
    if outcome == "dry-run":
        command.append("--dry-run")
    result = subprocess.run(command, cwd=checkout, capture_output=True, text=True)
    gates = ["format-check", "lint", "typecheck", "coverage", "migrations-check", "framework-check"]
    assert log.read_text().splitlines() == (gates[:2] if outcome == "failed" else gates)
    assert (result.returncode != 0) == (outcome == "failed"), result.stderr
    if outcome == "passed":
        evidence = json.loads(record.read_text())
        assert evidence["revision"] == evidence["diff_base"] == revision
        assert evidence["profile"] == "react-vite"
        assert evidence["targets"] == gates
        assert evidence["source"] == "source-checks"
    elif outcome == "dry-run":
        assert record.read_text() == "previous record\n"
    else:
        assert not record.exists()
