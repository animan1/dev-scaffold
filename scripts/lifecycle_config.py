"""Read lifecycle settings and recorded release metadata."""

import os
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from profile_metadata import APPLICATIONS, BACKUPS
from release_bundle import manifest_values


def read_inputs(path, keys=None):
    values = {}
    for line in path.read_text().splitlines():
        key, separator, value = line.strip().removeprefix("export ").partition("=")
        if separator and (keys is None or key.strip() in keys):
            words = shlex.split(value, comments=True)
            values[key.strip()] = " ".join(words)
    return values


def load_inputs(common, private, keys):
    values = read_inputs(common, keys)
    if private.exists():
        values.update(read_inputs(private, keys))
    return values


def write_inputs(path, values):
    """Replace a generated env file in one operation."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            for key, value in values.items():
                stream.write(f"{key}={shlex.quote(str(value))}\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def require_input(values, key, *paths):
    value = values.get(key)
    if not value:
        locations = " and ".join(map(str, paths))
        raise ValueError(f"Missing {key}. Checked {locations}.")
    return value


def load_profile(common, private, *, manifest=None):
    key = "SCAFFOLD_PROFILE"
    if manifest is not None:
        return require_input(manifest_values(manifest), key, manifest)
    return require_input(load_inputs(common, private, (key,)), key, common, private)


@dataclass(frozen=True)
class ComposeSettings:
    common: Path
    private: Path | None
    manifest: Path | None
    state_path: Path | None
    profile: str
    backup_profile: str
    application_source: str
    require_release_validation: str
    _compose_project: str
    postgres: bool
    development_profiles: tuple[str, ...]
    host_ingress: bool
    public_host: str
    monitoring: bool
    remote_db: bool = False
    postgres_listener: bool = False
    sqlite_path: Path | None = None

    def require_local_database(self):
        if self.remote_db:
            raise ValueError("Run database maintenance on the database host. This environment uses an SSH tunnel.")

    @property
    def compose_project(self):
        if not self._compose_project:
            raise ValueError("Missing or invalid COMPOSE_PROJECT_NAME. Run make prepare-<env>.")
        return self._compose_project


def load_compose_settings(common, private, manifest=None):
    keys = (
        "SCAFFOLD_PROFILE", "SCAFFOLD_BACKUP_PROFILE", "POSTGRES_HOST", "SQLITE_PATH", "DEV_COMPOSE_PROFILES",
        "HOST_INGRESS", "HOST_INGRESS_HOST", "MONITORING", "REMOTE_DB_TUNNEL", "POSTGRES_LOOPBACK_PORT",
        "APPLICATION_SOURCE", "COMPOSE_PROJECT_NAME", "DEPLOYMENT_STATE_PATH", "REQUIRE_RELEASE_VALIDATION",
    )
    values = load_inputs(common, private, keys) if private else read_inputs(common, keys)
    profile = require_input(values, "SCAFFOLD_PROFILE", common, private)
    backup = require_input(values, "SCAFFOLD_BACKUP_PROFILE", common, private)
    if profile not in APPLICATIONS or backup not in BACKUPS:
        raise ValueError("Unknown scaffold application or backup profile")
    remote = values.get("REMOTE_DB_TUNNEL", "0")
    if remote not in ("0", "1"):
        raise ValueError("REMOTE_DB_TUNNEL must be 0 or 1")
    sqlite_path = None
    if values.get("SQLITE_PATH"):
        if remote == "1" or values.get("POSTGRES_HOST"):
            raise ValueError("Choose either SQLITE_PATH or PostgreSQL, not both.")
        if profile != "react-vite" or values.get("APPLICATION_SOURCE") == "release":
            raise ValueError("SQLITE_PATH requires React/Vite development.")
        if "backup" in values.get("DEV_COMPOSE_PROFILES", "").split():
            raise ValueError("Backups require PostgreSQL.")
        relative = Path(values["SQLITE_PATH"])
        root = Path("backend/src/app")
        sqlite_path = root / relative
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or relative.suffix not in (".db", ".sqlite", ".sqlite3")
            or not sqlite_path.parent.is_dir()
            or sqlite_path.resolve() != sqlite_path.absolute()
        ):
            raise ValueError(
                "SQLITE_PATH must name a .db, .sqlite or .sqlite3 file in an existing directory "
                "under backend/src/app without symlinks."
            )
    listener = values.get("POSTGRES_LOOPBACK_PORT", "")
    if listener:
        require_port(listener, "POSTGRES_LOOPBACK_PORT")
        if remote == "1":
            raise ValueError("Set POSTGRES_LOOPBACK_PORT only on the host running PostgreSQL.")
    return ComposeSettings(
        common=common,
        private=private,
        manifest=manifest,
        state_path=Path(values["DEPLOYMENT_STATE_PATH"]) if values.get("DEPLOYMENT_STATE_PATH") else None,
        profile=profile,
        backup_profile="none" if remote == "1" else backup,
        application_source=values.get("APPLICATION_SOURCE", ""),
        require_release_validation=values.get("REQUIRE_RELEASE_VALIDATION", ""),
        _compose_project=values.get("COMPOSE_PROJECT_NAME", ""),
        postgres=values.get("POSTGRES_HOST") == "db",
        development_profiles=tuple(values.get("DEV_COMPOSE_PROFILES", "").split()),
        host_ingress=values.get("HOST_INGRESS") == "1",
        public_host=values.get("HOST_INGRESS_HOST", ""),
        monitoring=values.get("MONITORING") == "1",
        remote_db=remote == "1",
        postgres_listener=bool(listener),
        sqlite_path=sqlite_path,
    )


def require_port(value, key):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError(f"{key} must be a TCP port from 1 to 65535")
    return int(value)


@dataclass(frozen=True)
class FixtureConfiguration:
    path: Path
    host: str
    publication: Path
    certificates: Path
    local_tls: bool
    _values: dict

    def write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_inputs(self.path, self._values)


def fixture_configuration(path, common, example, *, project, host_ingress, profile, backup_profile):
    path = path.absolute()
    publication = path.parent / "publication"
    certificates = path.parent / "certs"
    keys = (
        "HOST_INGRESS", "HOST_INGRESS_HOST", "HTTP_PORT", "HTTPS_PORT",
        "VERIFY_ROUTE", "DJANGO_SECRET_KEY",
        "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "BACKUP_PASSWORD",
    )
    inputs = load_inputs(common, example, (*keys, "MONITORING"))
    if host_ingress:
        inputs["HOST_INGRESS"] = host_ingress
    for key in keys:
        require_input(inputs, key, common, example)
    defaults = read_inputs(common, ("SCAFFOLD_PROFILE", "SCAFFOLD_BACKUP_PROFILE"))
    profile = profile or require_input(defaults, "SCAFFOLD_PROFILE", common)
    backup = backup_profile or require_input(defaults, "SCAFFOLD_BACKUP_PROFILE", common)
    if profile not in APPLICATIONS or backup not in BACKUPS:
        raise ValueError("Unknown scaffold application or backup profile")
    host = inputs["HOST_INGRESS_HOST"]
    if inputs["HOST_INGRESS"] not in ("0", "1"):
        raise ValueError("HOST_INGRESS must be 0 or 1")
    values = {
        **inputs,
        "SCAFFOLD_PROFILE": profile,
        "SCAFFOLD_BACKUP_PROFILE": backup,
        "COMPOSE_PROJECT_NAME": project,
        "APPLICATION_SOURCE": "release",
        "REQUIRE_RELEASE_VALIDATION": "0",
        "HTTP_PORT": require_port(inputs["HTTP_PORT"], "HTTP_PORT"),
        "HTTPS_PORT": require_port(inputs["HTTPS_PORT"], "HTTPS_PORT"),
        "RELEASE_BIND_ADDRESS": "127.0.0.1",
        "INGRESS_CERTS_PATH": certificates,
        "PROD_ENV_FILE": path,
        "HTTPS_CA": certificates / "server.crt",
        "DJANGO_ALLOWED_HOSTS": f"localhost,127.0.0.1,{host}",
        "DJANGO_CSRF_TRUSTED_ORIGINS": f"https://{host}",
        "BACKUP_PUBLICATION_PATH": publication,
        "BACKUP_RUNTIME_GID": os.getgid(),
    }
    return FixtureConfiguration(path, host, publication, certificates, inputs["HOST_INGRESS"] == "0", values)


@dataclass(frozen=True)
class VerificationSettings:
    common: Path
    private: Path
    _values: dict[str, str]

    def _required(self, key):
        return require_input(self._values, key, self.common, self.private)

    @property
    def route(self):
        route = self._required("VERIFY_ROUTE")
        if route not in ("local-http", "https", "origin"):
            raise ValueError("Invalid VERIFY_ROUTE")
        return route

    @property
    def profile(self):
        manifest = self.manifest if self.route == "origin" else None
        return load_profile(self.common, self.private, manifest=manifest)

    @property
    def host(self):
        return self._required("APP_HOST" if self.route == "local-http" else "HOST_INGRESS_HOST")

    @property
    def host_ingress(self):
        value = self._required("HOST_INGRESS")
        if value not in ("0", "1"):
            raise ValueError("HOST_INGRESS must be 0 or 1")
        return value == "1"

    @property
    def http_port(self):
        return require_port(self._required("HTTP_PORT"), "HTTP_PORT")

    @property
    def https_port(self):
        return require_port(self._required("HTTPS_PORT"), "HTTPS_PORT")

    @property
    def ca(self):
        return self._values.get("HTTPS_CA") if self.host_ingress else self._required("HTTPS_CA")

    @cached_property
    def manifest(self):
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        return Path("deploy/releases") / f"{revision}.env"

    @property
    def project(self):
        return self._required("COMPOSE_PROJECT_NAME")


def load_verification_settings(common, private):
    keys = (
        "VERIFY_ROUTE", "APP_HOST", "HOST_INGRESS", "HOST_INGRESS_HOST",
        "HTTP_PORT", "HTTPS_PORT", "HTTPS_CA", "COMPOSE_PROJECT_NAME",
    )
    return VerificationSettings(common, private, load_inputs(common, private, keys))
