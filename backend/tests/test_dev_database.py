import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("url", "engine", "name"),
    [
        ("postgresql://app:unused@unused/app", "django.db.backends.postgresql", "app"),
        (
            "sqlite:////tmp/source-check.sqlite3",
            "django.db.backends.sqlite3",
            "/tmp/source-check.sqlite3",
        ),
        ("", "django.db.backends.sqlite3", "db.sqlite3"),
    ],
)
def test_development_database_follows_explicit_url(url: str, engine: str, name: str) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from django.conf import settings; print(json.dumps(settings.DATABASES['default']))",
        ],
        env={
            "DATABASE_URL": url,
            "DJANGO_SETTINGS_MODULE": "app.project.settings.dev",
            "DJANGO_SECRET_KEY": "settings-only-test-secret",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    configured = json.loads(result.stdout)
    assert configured["ENGINE"] == engine
    assert str(configured["NAME"]).endswith(name)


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
