# pyright: reportConstantRedefinition=false
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.core.management.utils import get_random_secret_key

from .base import *  # noqa: F403,F401
from .base import env, postgres_database

DEBUG = True

host = env("POSTGRES_HOST", default="")
sqlite_path = env("SQLITE_PATH", default="")
if bool(host) == bool(sqlite_path):
    raise ImproperlyConfigured("Set exactly one of POSTGRES_HOST and SQLITE_PATH for development.")
if host:
    DATABASES = {"default": postgres_database()}
else:
    BASE_DIR = Path(__file__).resolve().parent.parent.parent
    path = Path(sqlite_path)
    if path.is_absolute() or ".." in path.parts:
        raise ImproperlyConfigured("SQLITE_PATH must be relative to backend/src/app.")
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:" if sqlite_path == ":memory:" else str(BASE_DIR / path),
        }
    }

existing_secret = globals().get("SECRET_KEY")
if existing_secret is not None:
    SECRET_KEY: str = existing_secret  # type: ignore[no-redef]
else:
    SECRET_KEY = get_random_secret_key()
