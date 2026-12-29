# pyright: reportConstantRedefinition=false
from pathlib import Path

from django.core.management.utils import get_random_secret_key

from .base import *  # noqa: F403,F401
from .base import env, postgres_database

DEBUG = True

if env("POSTGRES_HOST", default=""):
    DATABASES = {"default": postgres_database()}
elif env("DATABASE_URL", default=""):
    DATABASES = {"default": env.db("DATABASE_URL")}
else:
    BASE_DIR = Path(__file__).resolve().parent.parent.parent
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(BASE_DIR / "db.sqlite3"),
        }
    }

existing_secret = globals().get("SECRET_KEY")
if existing_secret is not None:
    SECRET_KEY: str = existing_secret  # type: ignore[no-redef]
else:
    SECRET_KEY = get_random_secret_key()
