import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        ({}, "Set exactly one"),
        ({"POSTGRES_HOST": "db", "SQLITE_PATH": "two.sqlite3"}, "Set exactly one"),
        ({"DATABASE_URL": ""}, "Remove DATABASE_URL"),
        ({"DATABASE_URL": "postgresql://app:private@db/app"}, "Remove DATABASE_URL"),
        ({"SQLITE_PATH": "/tmp/unmounted.db"}, "relative to backend/src/app"),
        ({"SQLITE_PATH": "../outside.db"}, "relative to backend/src/app"),
        ({"SQLITE_PATH": "db.sqlite3"}, "db.sqlite3"),
        ({"SQLITE_PATH": "cases/demo.sqlite3"}, "cases/demo.sqlite3"),
        ({"SQLITE_PATH": ":memory:"}, ":memory:"),
    ],
)
def test_development_database_requires_an_explicit_choice(
    inputs: dict[str, str], expected: str
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from django.conf import settings; print(json.dumps(settings.DATABASES['default']))",
        ],
        env={
            **inputs,
            "DJANGO_SETTINGS_MODULE": "app.project.settings.dev",
            "DJANGO_SECRET_KEY": "settings-only-test-secret",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        capture_output=True,
        text=True,
    )
    if result.returncode:
        assert expected not in ("db.sqlite3", "cases/demo.sqlite3", ":memory:")
        assert expected in result.stderr
        assert "private@" not in result.stderr
        return
    configured = json.loads(result.stdout)
    assert configured["ENGINE"] == "django.db.backends.sqlite3"
    assert str(configured["NAME"]).endswith(expected)


@pytest.mark.parametrize("mode", ["prod", "dev"])
@pytest.mark.parametrize("host", ["db", "remote-db-tunnel"])
def test_postgres_settings_use_literal_credentials(mode: str, host: str) -> None:
    values = {
        "POSTGRES_HOST": host,
        "POSTGRES_DB": "tenant",
        "POSTGRES_USER": "app@tenant",
        "POSTGRES_PASSWORD": "p@ss:/?#%$w",
    }
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from django.conf import settings; print(json.dumps(settings.DATABASES['default']))",
        ],
        env={
            "PATH": os.defpath,
            **values,
            "DJANGO_SETTINGS_MODULE": f"app.project.settings.{mode}",
            "DJANGO_SECRET_KEY": "test-only",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    database = json.loads(result.stdout)
    assert database["ENGINE"] == "django.db.backends.postgresql"
    assert database["HOST"] == host
    assert database["USER"] == values["POSTGRES_USER"]
    assert database["PASSWORD"] == values["POSTGRES_PASSWORD"]
    assert database["NAME"] == values["POSTGRES_DB"]
