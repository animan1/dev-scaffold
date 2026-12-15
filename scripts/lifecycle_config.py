"""Read lifecycle settings and recorded release metadata."""

import shlex
from dataclasses import dataclass
from pathlib import Path

from release_bundle import manifest_values


def read_inputs(path, keys):
    values = {}
    for line in path.read_text().splitlines():
        key, separator, value = line.strip().removeprefix("export ").partition("=")
        if separator and key.strip() in keys:
            words = shlex.split(value, comments=True)
            if len(words) > 1:
                raise ValueError(f"Invalid {key.strip()} in {path}")
            values[key.strip()] = words[0] if words else ""
    return values


def load_inputs(common, private, keys):
    values = read_inputs(common, keys)
    if private.exists():
        values.update(read_inputs(private, keys))
    return values


def require_input(values, key, *paths):
    value = values.get(key)
    if not value:
        locations = " and ".join(map(str, paths))
        raise ValueError(f"Missing {key}. Checked {locations}.")
    return value


def load_profile(common, *, manifest=None):
    key = "SCAFFOLD_PROFILE"
    if manifest is not None:
        return require_input(manifest_values(manifest), key, manifest)
    return require_input(read_inputs(common, (key,)), key, common)


def require_port(value, key):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError(f"{key} must be a TCP port from 1 to 65535")
    return int(value)

@dataclass(frozen=True)
class VerificationSettings:
    route: str
    profile: str
    host: str
    host_ingress: bool = False
    http_port: int | None = None
    https_port: int | None = None
    ca: str | None = None
    manifest: Path | None = None
    project: str | None = None


def load_verification_settings(common, private):
    keys = (
        "VERIFY_ROUTE", "APP_HOST", "HOST_INGRESS", "HOST_INGRESS_HOST",
        "HTTP_PORT", "HTTPS_PORT", "PROD_HTTPS_CA", "RELEASE_FILE", "COMPOSE_PROJECT_NAME",
    )
    values = load_inputs(common, private, keys)

    def required(key):
        return require_input(values, key, common, private)

    def port(key):
        return require_port(required(key), key)

    route = required("VERIFY_ROUTE")
    if route == "local-http":
        return VerificationSettings(
            route, load_profile(common), required("APP_HOST"), http_port=port("HTTP_PORT")
        )
    if route not in ("public-https", "origin"):
        raise ValueError("Invalid VERIFY_ROUTE")
    ingress = required("HOST_INGRESS")
    if ingress not in ("0", "1"):
        raise ValueError("HOST_INGRESS must be 0 or 1")
    host_ingress = ingress == "1"
    host = required("HOST_INGRESS_HOST")
    https_port = None if host_ingress else port("HTTPS_PORT")
    if route == "public-https":
        return VerificationSettings(
            route, load_profile(common), host, host_ingress,
            https_port=https_port, ca=values.get("PROD_HTTPS_CA"),
        )
    manifest = Path(required("RELEASE_FILE"))
    return VerificationSettings(
        route, load_profile(common, manifest=manifest), host, host_ingress,
        http_port=port("HTTP_PORT"), https_port=https_port,
        ca=str(private.resolve().parent / "certs" / "server.crt"),
        manifest=manifest, project=required("COMPOSE_PROJECT_NAME"),
    )
