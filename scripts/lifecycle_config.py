"""Read lifecycle settings and recorded release metadata."""

import argparse
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path

def read_inputs(path, keys=None):
    values = {}
    for line in path.read_text().splitlines():
        key, separator, value = line.strip().removeprefix("export ").partition("=")
        if separator and (keys is None or key.strip() in keys):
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


def load_profile(common, *, manifest=None):
    key = "SCAFFOLD_PROFILE"
    if manifest is not None:
        from release_bundle import manifest_values

        return require_input(manifest_values(manifest), key, manifest)
    return require_input(read_inputs(common, (key,)), key, common)


def require_port(value, key):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError(f"{key} must be a TCP port from 1 to 65535")
    return int(value)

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
        return load_profile(self.common, manifest=manifest)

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
        return self._required("HTTPS_CA")

    @property
    def manifest(self):
        return Path(self._required("RELEASE_FILE"))

    @property
    def project(self):
        return self._required("COMPOSE_PROJECT_NAME")


def load_verification_settings(common, private):
    keys = (
        "VERIFY_ROUTE", "APP_HOST", "HOST_INGRESS", "HOST_INGRESS_HOST",
        "HTTP_PORT", "HTTPS_PORT", "HTTPS_CA", "RELEASE_FILE", "COMPOSE_PROJECT_NAME",
    )
    return VerificationSettings(common, private, load_inputs(common, private, keys))


def load_ephemeral_inputs(common, example, ingress_file):
    keys = (
        "HOST_INGRESS", "HOST_INGRESS_HOST", "HTTP_PORT", "HTTPS_PORT", "COMPOSE_PROJECT_NAME",
        "VERIFY_ROUTE", "DJANGO_SECRET_KEY", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB",
        "BACKUP_PASSWORD",
    )
    values = load_inputs(common, example, keys)
    if ingress_file:
        values.update(read_inputs(Path(ingress_file), ("HOST_INGRESS",)))
    values.setdefault("COMPOSE_PROJECT_NAME", Path.cwd().name + "-ephemeral")
    return values


def main():
    parser = argparse.ArgumentParser(description="Read the ephemeral Compose inputs.")
    parser.add_argument("common_env_file", type=Path)
    parser.add_argument("example_env_file", type=Path)
    parser.add_argument("ingress_env_file")
    options = parser.parse_args()
    try:
        values = load_ephemeral_inputs(
            options.common_env_file, options.example_env_file, options.ingress_env_file
        )
        print(
            values["COMPOSE_PROJECT_NAME"],
            require_port(require_input(values, "HTTP_PORT", options.example_env_file), "HTTP_PORT"),
            require_port(require_input(values, "HTTPS_PORT", options.example_env_file), "HTTPS_PORT"),
            require_input(values, "HOST_INGRESS_HOST", options.common_env_file, options.example_env_file),
            require_input(values, "HOST_INGRESS", options.common_env_file, options.example_env_file),
        )
    except (OSError, ValueError) as error:
        parser.exit(1, f"Unable to read ephemeral settings: {error}\n")


if __name__ == "__main__":
    main()
