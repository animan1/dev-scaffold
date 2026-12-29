"""Check or prepare lifecycle configuration."""

import argparse
import getpass
import glob
import grp
import json
import os
import pwd
import re
import secrets
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from lifecycle_config import fixture_configuration, load_inputs, read_inputs
from profile_metadata import APPLICATIONS, BACKUPS


class ConfigurationError(Exception):
    """Invalid preparation input with a message safe to display."""


def valid_host(host):
    if host == "*":
        return True
    if host.startswith("[") and host.endswith("]"):
        IPv6Address(host[1:-1])
        return True
    host = host.removeprefix(".")
    return len(host) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I)
        for label in host.split(".")
    )


def validate_ingress(config, application, *, public_host=""):
    try:
        services = config["services"]
        origin = services.get("nginx", services.get("web", {}))
        ports = origin.get("ports", [])
        if not ports or any(
            not ip_address(port.get("host_ip", "0.0.0.0")).is_loopback
            or port.get("protocol", "tcp") != "tcp"
            or not 1 <= int(port.get("published", 0)) <= 65535
            for port in ports
        ):
            raise ConfigurationError(
                "Host-ingress origin requires loopback TCP port bindings"
            )
        hosts = [
            host.strip().lower()
            for host in application["DJANGO_ALLOWED_HOSTS"].split(",")
        ]
        if not all(valid_host(host) for host in hosts):
            raise ConfigurationError("Invalid DJANGO_ALLOWED_HOSTS for host ingress")
        public = public_host
        if public:
            address = urlsplit("//" + public)
            domain = address.hostname or ""
            domain = f"[{domain}]" if ":" in domain else domain.rstrip(".")
            if (
                not valid_host(domain)
                or domain.startswith(("*", "."))
                or address.username is not None
                or address.password is not None
                or address.path
                or address.query
                or address.fragment
                or address.port is not None
            ):
                raise ConfigurationError("Invalid HOST_INGRESS_HOST")
            if not any(
                pattern == "*"
                or domain == pattern
                or (
                    pattern.startswith(".")
                    and (domain == pattern[1:] or domain.endswith(pattern))
                )
                for pattern in hosts
            ):
                raise ConfigurationError(
                    "HOST_INGRESS_HOST is not accepted by DJANGO_ALLOWED_HOSTS"
                )
        for value in application.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(","):
            if not value.strip():
                continue
            origin = urlsplit(value.strip())
            host = (origin.hostname or "").removeprefix("*.")
            host = f"[{host}]" if ":" in host else host
            if (
                origin.scheme != "https"
                or not valid_host(host)
                or origin.username is not None
                or origin.password is not None
                or origin.path
                or origin.query
                or origin.fragment
                or origin.port == 0
            ):
                raise ConfigurationError(
                    "DJANGO_CSRF_TRUSTED_ORIGINS requires HTTPS origins without paths or credentials"
                )
    except (KeyError, TypeError, ValueError):
        raise ConfigurationError("Invalid host-ingress configuration") from None


def validate_backup_path(value, name="BACKUP_LOCAL_PATH"):
    if not Path(value).is_absolute() or "\n" in value or "\r" in value:
        raise ConfigurationError(f"{name} must be an absolute host directory")


def run_host_command(command, privileged=False, *, interactive=False):
    if privileged and os.geteuid() != 0:
        sudo = ["sudo"] if interactive else ["sudo", "-n"]
        command = [*sudo, "--", *command]
    print("+ " + shlex.join(command), file=sys.stderr, flush=True)
    subprocess.run(command, check=True, stdin=subprocess.DEVNULL)


def prepare_backup_group(values, *, path, interactive=False, runtime_gid=None):
    project = values.get("COMPOSE_PROJECT_NAME") or Path.cwd().name
    name = values.get("BACKUP_GROUP") or f"{project}-backup"
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", name):
        raise ConfigurationError(
            "BACKUP_GROUP must be a valid host group name (up to 32 characters)"
        )
    try:
        group = grp.getgrnam(name)
    except KeyError:
        command = (
            ["dseditgroup", "-o", "create", name]
            if sys.platform == "darwin"
            else ["groupadd", name]
        )
        run_host_command(command, privileged=True, interactive=interactive)
        for attempt in range(3):
            try:
                group = grp.getgrnam(name)
                break
            except KeyError:
                if attempt == 2:
                    raise ConfigurationError(
                        f"Host group {name} was created but is not visible yet. "
                        "Rerun the prepare command."
                    ) from None
                time.sleep(1)
    if os.geteuid() != 0:
        operator = pwd.getpwuid(os.getuid())
        if (
            operator.pw_gid != group.gr_gid
            and operator.pw_name not in group.gr_mem
            and group.gr_gid not in os.getgroups()
        ):
            command = (
                [
                    "dseditgroup",
                    "-o",
                    "edit",
                    "-a",
                    operator.pw_name,
                    "-t",
                    "user",
                    name,
                ]
                if sys.platform == "darwin"
                else ["usermod", "-a", "-G", name, operator.pw_name]
            )
            run_host_command(command, privileged=True, interactive=interactive)
        if group.gr_gid not in {os.getgid(), *os.getgroups()}:
            print(
                f"Open a new login session to activate membership in {name}.",
                file=sys.stderr,
            )
    gid = str(group.gr_gid)
    if runtime_gid is not None and runtime_gid != gid:
        raise ConfigurationError(
            "BACKUP_RUNTIME_GID must match the selected BACKUP_GROUP"
        )
    if values.get("BACKUP_GROUP") != name:
        save_prod_input("BACKUP_GROUP", name, path=path)
    if values.get("BACKUP_RUNTIME_GID") != gid:
        save_prod_input("BACKUP_RUNTIME_GID", gid, path=path)


def read_backup_path(name, default=None):
    try:
        import readline
    except ImportError:
        print(
            "Directory completion unavailable in this Python; enter the full path.",
            file=sys.stderr,
        )
    else:

        def complete(text, state):
            matches = [
                path + os.sep
                for path in sorted(
                    glob.glob(glob.escape(os.path.expanduser(text)) + "*")
                )
                if os.path.isdir(path)
            ]
            return matches[state] if state < len(matches) else None

        readline.set_completer_delims("\t\n")
        readline.set_completer(complete)
        readline.parse_and_bind(
            "bind ^I rl_complete" if "libedit" in readline.__doc__ else "tab: complete"
        )
    prompt = f"{name} [{default}]: " if default else f"{name}: "
    return os.path.expanduser(input(prompt) or default or "")


def new_backup_password(config):
    backup = config["services"]["backup"]
    if backup["environment"]["RESTIC_REPOSITORY"] != "/backups":
        raise ConfigurationError(
            "Custom backup repositories require their original BACKUP_PASSWORD"
        )
    for mount in backup.get("volumes", []):
        if mount["target"] not in ("/backups", "/publication"):
            continue
        if mount["type"] == "bind":
            path = Path(mount["source"].replace("$$", "$"))
            if path.exists() and (not path.is_dir() or any(path.iterdir())):
                raise ConfigurationError(
                    "Existing backup storage requires its original BACKUP_PASSWORD; "
                    "no replacement generated"
                )
        elif mount["type"] == "volume":
            name = config["volumes"][mount["source"]]["name"]
            try:
                result = subprocess.run(
                    ["docker", "volume", "ls", "--format", "{{.Name}}"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
            except (OSError, subprocess.CalledProcessError):
                raise ConfigurationError(
                    "Cannot establish whether backup storage is new; supply BACKUP_PASSWORD"
                ) from None
            if name in result.stdout.splitlines():
                raise ConfigurationError(
                    "Existing backup volume requires its original BACKUP_PASSWORD; "
                    "no replacement generated"
                )
    return secrets.token_urlsafe(48)


def prompt_backup_input(name, secret=True, default=None, config=None, *, path):
    if not path:
        raise ConfigurationError(
            f"Missing required backup input: {name}; supply it for non-interactive use"
        )
    try:
        if secret:
            if name == "BACKUP_PASSWORD":
                print("Leave blank to generate a password for new backup storage only.")
            value = getpass.getpass(f"{name}: ")
        elif name in ("BACKUP_LOCAL_PATH", "BACKUP_PUBLICATION_PATH"):
            value = read_backup_path(name, default)
        else:
            value = input(f"{name} [{default}]: ") or default or ""
    except (EOFError, OSError, KeyboardInterrupt):
        raise ConfigurationError(f"Unable to read {name} from the terminal") from None
    if not value.strip() and name == "BACKUP_PASSWORD" and config is not None:
        value = new_backup_password(config)
        print("Generated backup password saved privately; preserve it for recovery.")
    if not value.strip():
        raise ConfigurationError(f"{name} cannot be empty")
    if name in ("BACKUP_LOCAL_PATH", "BACKUP_PUBLICATION_PATH"):
        validate_backup_path(value, name)
    save_prod_input(name, value, path=path)
    return value


def save_prod_input(name, value, *, path, replace=False):
    # Compose double-quoted dotenv values support JSON escapes and $$ for a
    # literal dollar. Keep existing configuration bytes and credentials intact.
    if name in ("HOST_INGRESS", "LOCAL_TLS", "HTTP_PORT", "SCAFFOLD_PROFILE", "SCAFFOLD_BACKUP_PROFILE",
                "COMPOSE_PROJECT_NAME", "APPLICATION_SOURCE", "REQUIRE_RELEASE_VALIDATION"):
        encoded = value
    else:
        encoded = json.dumps(value.replace("$", "$$"), ensure_ascii=False)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "r+", encoding="utf-8", newline="") as private:
            original = private.read()
            assignment = f"{name}={encoded}"
            value_pattern = r"[^\r\n]*" if replace else r"""[ \t]*(?:""|'')?[ \t]*"""
            pattern = rf"(?m)^{re.escape(name)}={value_pattern}(?=\r?$)"
            updated, replacements = re.subn(pattern, lambda _: assignment, original, count=1)
            if replacements:
                private.seek(0)
                private.write(updated)
                private.truncate()
            else:
                private.write(f"\n{assignment}\n")
    except OSError:
        raise ConfigurationError(
            f"Unable to save {name} in the private configuration"
        ) from None


def valid_remote_input(name, value):
    if not value.strip():
        return False
    if name.endswith("_FILE"):
        path = Path(value)
        return path.is_absolute() and path.is_file() and os.access(path, os.R_OK)
    return bool(re.fullmatch(r"[A-Za-z0-9_.][A-Za-z0-9_.-]*", value))


def ssh_file_defaults(values):
    # OpenSSH expands Host rules locally. -G prints configuration without opening a connection.
    try:
        config = subprocess.check_output(
            [
                "ssh", "-G", "-l", values["REMOTE_DB_SSH_USER"],
                "-p", values.get("REMOTE_DB_SSH_PORT") or "22", values["REMOTE_DB_SSH_HOST"],
            ],
            text=True, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return {}
    defaults = {}
    for key, field in (
        ("identityfile", "REMOTE_DB_SSH_IDENTITY_FILE"),
        ("userknownhostsfile", "REMOTE_DB_SSH_KNOWN_HOSTS_FILE"),
    ):
        readable = set()
        for line in config.splitlines():
            name, _, value = line.partition(" ")
            if name != key:
                continue
            for candidate in value.split() if key == "userknownhostsfile" else [value]:
                path = os.path.expanduser(candidate)
                if valid_remote_input(field, path):
                    readable.add(path)
        if len(readable) == 1:
            defaults[field] = readable.pop()
    return defaults


def prepare_remote_inputs(values, *, path, interactive):
    defaults = None
    for name in (
        "REMOTE_DB_SSH_HOST",
        "REMOTE_DB_SSH_USER",
        "REMOTE_DB_SSH_IDENTITY_FILE",
        "REMOTE_DB_SSH_KNOWN_HOSTS_FILE",
    ):
        value = values.get(name, "")
        if name.endswith("_FILE") and value:
            value = os.path.expanduser(value)
        while True:
            valid = valid_remote_input(name, value)
            if valid and name == "REMOTE_DB_SSH_KNOWN_HOSTS_FILE":
                valid = not Path(value).samefile(values["REMOTE_DB_SSH_IDENTITY_FILE"])
            if valid:
                if value != values.get(name):
                    save_prod_input(name, value, path=path, replace=True)
                values[name] = value
                break
            if not interactive:
                raise ConfigurationError(
                    f"Missing or invalid required production input: {name}; supply it for non-interactive use"
                )
            if name.endswith("_FILE") and defaults is None:
                defaults = ssh_file_defaults(values)
            default = (defaults or {}).get(name, "")
            if value:
                print(f"Invalid {name}; try again or press Ctrl-C to abort.")
            try:
                prompt = f"{name} [{default}]: " if default else f"{name}: "
                value = os.path.expanduser(input(prompt) or default)
            except (EOFError, OSError, KeyboardInterrupt):
                raise ConfigurationError(f"Setup aborted while reading {name}") from None


def read_prod_inputs(path):
    # Use Compose's dotenv parsing and precedence without loading services or
    # requiring a path before the operator has had an opportunity to supply it.
    try:
        resolved = subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                str(path),
                "-f",
                "-",
                "config",
                "--environment",
            ],
            input="services: {}\n",
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        raise ConfigurationError("Unable to read the private configuration") from None
    return dict(
        line.split("=", 1) for line in resolved.stdout.splitlines() if "=" in line
    )


def validate_database_settings(values, *, path, require_postgres, fix):
    if not require_postgres:
        return
    if "DATABASE_URL" in values:
        database = urlsplit(values["DATABASE_URL"])
        if database.scheme not in ("postgres", "postgresql") or database.hostname != "db":
            raise ConfigurationError(
                "This configuration requires the Compose PostgreSQL database. "
                "The configured DATABASE_URL was preserved."
            )
        return
    if not fix:
        raise ConfigurationError("Missing required input: DATABASE_URL")
    user, password, database = (
        quote(values.get(key) or "app", safe="")
        for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    )
    save_prod_input("DATABASE_URL", f"postgresql://{user}:{password}@db:5432/{database}", path=path)
    print("Configured DATABASE_URL for PostgreSQL.")


def normalize_prod_make_inputs(path):
    path = Path(path)
    original = path.read_bytes().decode()
    normalized = []
    saved = {}
    for line in original.splitlines(keepends=True):
        key, separator, value = line.partition("=")
        key = key.strip()
        if separator and key in ("RELEASE_REVISION", "RELEASE_IMAGE_PREFIX"):
            continue
        if separator and key in ("HOST_INGRESS", "LOCAL_TLS", "HTTP_PORT"):
            match = re.fullmatch(r"""\s*(['"]?)([0-9]+)\1(\s*(?:\#[^\r\n]*)?\s*)""", value)
            if match:
                saved[key] = match[2]
                comment = match[3].strip()
                if comment:
                    normalized.append(f"{comment}\n")
                line = f"{key}={match[2]}\n"
            elif key != "HTTP_PORT":
                raise ConfigurationError(f"{key} must be 0 or 1")
            else:
                saved[key] = value.strip()
        normalized.append(line)
    contents = "".join(normalized)
    if contents != original:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as replacement:
            temporary_path = Path(replacement.name)
            try:
                replacement.write(contents.encode())
                replacement.close()
                temporary_path.replace(path)
            finally:
                temporary_path.unlink(missing_ok=True)
    return saved


def prepare_tls_mode(default_ingress, default_local, *, path, interactive=False):
    saved = normalize_prod_make_inputs(path)
    ingress = saved.get("HOST_INGRESS", default_ingress)
    missing = []
    for name, default in (
        ("HOST_INGRESS", default_ingress),
        ("LOCAL_TLS", default_local),
    ):
        if name in saved:
            if saved[name] not in ("0", "1"):
                raise ConfigurationError(f"{name} must be 0 or 1")
            continue
        value = default
        if interactive and (name == "HOST_INGRESS" or ingress == "0"):
            description = (
                "Use a host proxy for HTTPS" if name == "HOST_INGRESS"
                else "Generate a self-signed certificate for local HTTPS"
            )
            print(description)
            try:
                value = input(f"{name} (0 or 1) [{default}]: ").strip() or default
            except (EOFError, KeyboardInterrupt):
                raise ConfigurationError(f"Unable to read {name} from the terminal") from None
        if value not in ("0", "1"):
            raise ConfigurationError(f"{name} must be 0 or 1")
        if name == "HOST_INGRESS":
            ingress = value
        missing.append((name, value))
    for name, value in missing:
        save_prod_input(name, value, path=path)
    return saved | dict(missing)


def prepare_http_port(*, path, port="", fix=True, interactive=False):
    name = "HTTP_PORT"
    configured = port
    if fix and not port and interactive:
        try:
            port = input("HTTP port (HTTP_PORT) [18080]: ").strip() or "18080"
        except (EOFError, OSError, KeyboardInterrupt):
            raise ConfigurationError("Unable to read HTTP_PORT from the terminal") from None
    if fix and not port:
        port = "18080"
    if port and (not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535):
        raise ConfigurationError("HTTP_PORT must be a TCP port from 1 to 65535")
    if fix and port and not configured:
        save_prod_input(name, port, path=path)


def tls_inputs_valid(directory, seconds=0):
    key, certificate = directory / "server.key", directory / "server.crt"
    check = ["openssl", "x509", "-in", str(certificate), "-noout", "-checkend"]
    return key.is_file() and subprocess.run(
        [*check, str(seconds)], capture_output=True, check=False
    ).returncode == 0


def validate_release_tls(config):
    for service in config["services"].values():
        for volume in service.get("volumes", []):
            if volume.get("target") == "/etc/nginx/certs" and volume.get("type") == "bind":
                directory = Path(volume["source"])
                if tls_inputs_valid(directory):
                    return
                raise ConfigurationError(f"Invalid TLS inputs in {directory}; run make prepare-<env>")
    raise ConfigurationError("Missing release TLS certificate mount; run make prepare-<env>")


def prepare_local_tls(host, *, generate, fix, directory, days, renew_before):
    key, certificate = directory / "server.key", directory / "server.crt"
    if tls_inputs_valid(directory, renew_before if fix and generate else 0):
        return
    if not fix or not generate:
        raise ConfigurationError(
            "Install valid production TLS inputs, or set LOCAL_TLS=1 and run make prepare-prod"
        )
    previous_umask = os.umask(0o077)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
                "-keyout", str(key), "-out", str(certificate), "-days", str(days),
                "-subj", f"/CN={host}",
                "-addext", f"subjectAltName=DNS:{host},IP:127.0.0.1,DNS:localhost",
            ],
            check=True,
        )
    finally:
        os.umask(previous_umask)


def prepare_backup_path(values, *, path, interactive, project):
    value = values.get("BACKUP_LOCAL_PATH", "")
    if value.strip():
        validate_backup_path(value)
    publication = values.get("BACKUP_PUBLICATION_PATH", "")
    if not publication.strip():
        if not interactive:
            raise ConfigurationError("Missing required backup input: BACKUP_PUBLICATION_PATH")
        default = (
            str(Path(value).with_name(Path(value).name + "-publication"))
            if value
            else str(
                Path.home() / ".local/share" / project / "backups-publication"
            )
        )
        publication = prompt_backup_input(
            "BACKUP_PUBLICATION_PATH", secret=False, default=default, path=path
        )
    validate_backup_path(publication, "BACKUP_PUBLICATION_PATH")
    destination = Path(publication).resolve()
    if value:
        source = Path(value).resolve()
        same = source.exists() and destination.exists() and source.samefile(destination)
        if (
            source.is_relative_to(destination)
            or destination.is_relative_to(source)
            or same
        ):
            raise ConfigurationError(
                "Source and publication repositories must be separate, non-nested directories"
            )


def validate(
    config,
    application_service="backend",
    *,
    interactive=True,
    path=None,
    dev=False,
    host_ingress=False,
    public_host="",
):
    services = config["services"]
    application = services[application_service]["environment"]
    if host_ingress:
        validate_ingress(config, application, public_host=public_host)
    if dev and urlsplit(application.get("DATABASE_URL") or "").scheme in ("", "sqlite", "sqlite3"):
        if "backup" in services:
            raise ConfigurationError("Development backups require PostgreSQL.")
        return
    database = services["db"]["environment"]
    for environment, names in (
        (database, ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")),
        (application, ("DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS", "DATABASE_URL")),
    ):
        for name in names:
            if not str(environment.get(name) or "").strip():
                raise ConfigurationError(f"Missing required production input: {name}")
    url = urlsplit(application["DATABASE_URL"])
    if (
        url.scheme not in ("postgres", "postgresql")
        or not url.hostname
        or not url.username
        or not url.password
        or not url.path.strip("/")
        or url.port == 0
    ):
        raise ConfigurationError("Invalid production input: DATABASE_URL")
    if url.hostname == "db" and (
        unquote(url.username) != database["POSTGRES_USER"]
        or unquote(url.password) != database["POSTGRES_PASSWORD"]
        or unquote(url.path[1:]) != database["POSTGRES_DB"]
    ):
        raise ConfigurationError("DATABASE_URL does not match the database credentials")
    return validate_backup_inputs(config, interactive=interactive, path=path)


def validate_backup_inputs(config, *, interactive=True, path):
    services = config["services"]
    changed = False
    if "backup" in services:
        backup = services["backup"]["environment"]
        for name in (
            "POSTGRES_USER",
            "POSTGRES_DB",
            "POSTGRES_PASSWORD",
            "RESTIC_REPOSITORY",
            "RESTIC_PASSWORD",
        ):
            if not str(backup.get(name) or "").strip():
                source = {
                    "RESTIC_REPOSITORY": "BACKUP_REPOSITORY",
                    "RESTIC_PASSWORD": "BACKUP_PASSWORD",
                }.get(name, name)
                if interactive and source in ("BACKUP_PASSWORD", "BACKUP_REPOSITORY"):
                    prompt_backup_input(source, config=config, path=path)
                    changed = True
                else:
                    raise ConfigurationError(f"Missing required backup input: {source}")
    return changed


def validate_runtime(config, settings, application):
    return validate(
        config, application, interactive=False, dev=settings.application_source == "checkout",
        host_ingress=settings.host_ingress, public_host=settings.public_host,
    )


def prepare_backup_paths(config, *, fix=True, interactive=False):
    services = config["services"]
    if "backup" not in services:
        return
    try:
        uid, gid = map(int, services["backup"]["user"].split(":"))
        if uid <= 0 or gid < 0:
            raise ConfigurationError("Backup paths require a dedicated service UID:GID")
        changes = []
        for mount in services["backup"].get("volumes", []):
            if mount.get("type") != "bind" or mount["target"] not in (
                "/backups",
                "/publication",
            ):
                continue
            path = Path(mount["source"].replace("$$", "$"))
            if path.is_symlink() or Path.cwd().is_relative_to(path):
                raise ConfigurationError("Backup preparation cannot own this path")
            for name, service in services.items():
                if name in ("backup", "backup-init"):
                    continue
                for other in service.get("volumes", []):
                    if (
                        other.get("type") != "bind"
                        or Path(other["source"].replace("$$", "$")) != path
                    ):
                        continue
                    other_uid, other_gid = map(int, service["user"].split(":"))
                    groups = {other_gid, *map(int, service.get("group_add", []))}
                    if other_uid <= 0 or gid not in groups:
                        raise ConfigurationError(
                            "Shared backup paths require a common service group"
                        )
            # The operator and fixed-UID worker always share host storage.
            mode = 0o2770
            existing = path.stat() if path.exists() else None
            if existing:
                if not stat.S_ISDIR(existing.st_mode):
                    raise ConfigurationError("Backup preparation requires directories")
                if existing.st_gid != gid and any(path.iterdir()):
                    setting = (
                        "BACKUP_PUBLICATION_PATH"
                        if mount["target"] == "/publication"
                        else "BACKUP_LOCAL_PATH"
                    )
                    raise ConfigurationError(
                        f"{setting} points to {path}, a nonempty directory with GID "
                        f"{existing.st_gid}. BACKUP_RUNTIME_GID requires GID {gid}. "
                        "An explicit ownership migration is required."
                    )
                actual = (
                    existing.st_uid,
                    existing.st_gid,
                    stat.S_IMODE(existing.st_mode),
                )
                if actual == (existing.st_uid, gid, mode):
                    continue
            if not fix:
                raise ConfigurationError(f"Backup directory needs preparation: {path}")
            owner = ["-g", str(gid)]
            privileged = (
                existing is not None and existing.st_uid != os.geteuid()
            ) or gid not in {os.getgid(), *os.getgroups()}
            if privileged:
                owner += ["-o", str(existing.st_uid if existing else os.getuid())]
            changes.append(["install", "-d", *owner, "-m", f"{mode:o}", str(path)])
        for command in changes:
            run_host_command(command, privileged="-o" in command, interactive=interactive)
    except (KeyError, TypeError, ValueError):
        raise ConfigurationError(
            "Backup path consumers must declare numeric UID:GID ownership"
        ) from None
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt):
        raise ConfigurationError(
            "Backup directory preparation requires host ownership privileges"
        ) from None


def deployment_state_path(directory, project, environment):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ConfigurationError("Deployment state needs a valid Compose project name")
    if environment not in ("dev", "prod", "ephemeral"):
        raise ConfigurationError("Invalid deployment state environment")
    return validate_state_path(Path(directory) / project / environment)


def validate_state_path(state):
    if state is None:
        raise ConfigurationError("Missing DEPLOYMENT_STATE_PATH. Run make prepare-<env> first.")
    state = Path(state)
    base = state.parent.parent
    if not state.is_absolute() or base.resolve().is_relative_to(Path.cwd().resolve()):
        raise ConfigurationError("DEPLOYMENT_STATE_DIR must be absolute and outside the checkout")
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name) for name in (state.parent.name, state.name)):
        raise ConfigurationError("Invalid deployment state path")
    if state.parent.is_symlink() or state.is_symlink():
        raise ConfigurationError("Deployment state project and environment must be directories")
    return base.resolve() / state.parent.name / state.name


def ensure_deployment_state(state):
    try:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise ConfigurationError("Unable to prepare the deployment state directory") from None
    verify_deployment_state(state)
    print(f"Deployment state directory ready: {state}")


def verify_deployment_state(state):
    try:
        info = state.stat()
    except FileNotFoundError:
        raise ConfigurationError(
            "Deployment state is missing. Run make prepare-<env> first."
        ) from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ConfigurationError(
            "Deployment state directory must be owned by this user with mode 700"
        )


def make_config(target, *settings):
    command = [
        "make",
        "--no-print-directory",
        "-f",
        str(Path(__file__).resolve().parents[1] / "Makefile"),
        target,
        *settings,
    ]
    try:
        return json.loads(subprocess.check_output(command, text=True))
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError):
        raise ConfigurationError(f"Unable to resolve configuration with make {target}") from None


class ConfigurationPreparation:
    def __init__(self, path, *, dev, mode):
        self.path = path
        self.dev = dev
        self.fix = mode != "check"
        self.interactive = mode == "interactive"
        self.target = "dev" if dev else "prod"
        self.env_file_setting = f"{self.target.upper()}_ENV_FILE={path}"

    def render_config(self, *settings):
        return make_config(
            f".{self.target}-compose-config", self.env_file_setting, *settings
        )

    def backup_enabled(self, values):
        if values.get("REMOTE_DB_TUNNEL") == "1":
            return False
        selected = make_config("profiles", self.env_file_setting)["selected"]
        return selected["backup"] != "none" and (
            not self.dev or "backup" in values.get("DEV_COMPOSE_PROFILES", "").split()
        )

    def validate_ingress_inputs(self, values):
        ingress = values.get("HOST_INGRESS", "0" if self.dev else "1")
        local_tls = values.get("LOCAL_TLS", "0")
        port = values.get("HTTP_PORT", "")
        if ingress not in ("0", "1") or local_tls not in ("0", "1"):
            raise ConfigurationError("HOST_INGRESS and LOCAL_TLS must be 0 or 1")
        if self.fix:
            saved = prepare_tls_mode(
                ingress, local_tls, path=self.path, interactive=self.interactive
            )
            values.update(saved)
            port = saved.get("HTTP_PORT", "")
        if not self.dev or port:
            prepare_http_port(
                path=self.path,
                port=port,
                fix=self.fix,
                interactive=self.interactive,
            )
        return values.get("HOST_INGRESS", ingress), values.get("LOCAL_TLS", local_tls)

    def validate_model(self, config, *, ingress, public_host, interactive=False):
        return validate(
            config,
            "app" if "app" in config["services"] else "backend",
            dev=self.dev,
            host_ingress=ingress == "1",
            public_host=public_host,
            interactive=interactive,
            path=self.path,
        )

    def validate_settings(self, values, *, backup):
        validate_database_settings(
            values, path=self.path, require_postgres=backup or not self.dev, fix=self.fix
        )
        ingress, local_tls = self.validate_ingress_inputs(values)
        values.update(HOST_INGRESS=ingress, LOCAL_TLS=local_tls)
        public_host = values.get("HOST_INGRESS_HOST", "")
        settings = ()
        if backup:
            project = Path.cwd().name
            if self.dev:
                project = f"{project}-dev"
            prepare_backup_path(
                values, path=self.path, interactive=self.interactive, project=project
            )
            if self.fix and not values.get("BACKUP_RUNTIME_GID"):
                # Resolve and validate the service model before provisioning its group.
                settings = (f"BACKUP_RUNTIME_GID={os.getgid()}",)
        config = self.render_config(*settings)
        if self.validate_model(
            config, ingress=ingress, public_host=public_host, interactive=self.interactive
        ):
            config = self.render_config(*settings)
            self.validate_model(config, ingress=ingress, public_host=public_host)
        return config

    def prepare_environment(self, config, values, *, backup):
        ingress = values["HOST_INGRESS"]
        public_host = values.get("HOST_INGRESS_HOST", "")
        if backup and self.fix:
            prepare_backup_group(
                {**values, "COMPOSE_PROJECT_NAME": config["name"]},
                path=self.path, interactive=self.interactive,
                runtime_gid=os.getenv("BACKUP_RUNTIME_GID"),
            )
            config = self.render_config()
            self.validate_model(config, ingress=ingress, public_host=public_host)
        prepare_backup_paths(config, fix=self.fix, interactive=self.interactive)
        if self.fix:
            prepare_backup_paths(config, fix=False)

    def run(self):
        values = read_prod_inputs(self.path)
        if values.get("REMOTE_DB_TUNNEL") == "1":
            prepare_remote_inputs(values, path=self.path, interactive=self.interactive)
        backup = self.backup_enabled(values)
        config = self.validate_settings(values, backup=backup)
        if self.dev and self.fix and not backup and not values.get("BACKUP_PUBLICATION_PATH", "").strip():
            publication = Path.home() / ".local/share" / config["name"] / "backups-publication"
            save_prod_input("BACKUP_PUBLICATION_PATH", str(publication), path=self.path)
        self.prepare_environment(config, values, backup=backup)
        return config, values


def prepare_fixture(settings):
    settings.publication.mkdir(parents=True, exist_ok=True)
    settings.publication.chmod(0o2770)


def prepare_state(common, private, environment, *, fix):
    keys = ("PROJECT_NAME", "DEPLOYMENT_STATE_DIR")
    inputs = load_inputs(common, Path(private), keys) if common else read_inputs(Path(private), keys)
    directory = inputs.get("DEPLOYMENT_STATE_DIR") or Path(
        os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state"
    ) / "dev-scaffold"
    project = inputs.get("PROJECT_NAME") or Path.cwd().name
    state = deployment_state_path(directory, project, environment)
    if fix:
        ensure_deployment_state(state)
        if read_inputs(Path(private), ("DEPLOYMENT_STATE_PATH",)).get("DEPLOYMENT_STATE_PATH") != str(state):
            save_prod_input("DEPLOYMENT_STATE_PATH", str(state), path=private, replace=True)
    else:
        verify_deployment_state(state)


def run_configuration(options):
    preparation = None
    if options.mode == "fixture":
        settings = fixture_configuration(
            Path(options.env_file), options.common_env_file, options.example_env_file,
            project=options.project_name, host_ingress=options.host_ingress,
            profile=options.profile, backup_profile=options.backup_profile,
        )
        settings.write()
        prepare_fixture(settings)
        local_tls = settings.local_tls
        tls = dict(
            host=settings.host, generate=True, fix=True, directory=settings.certificates,
            days=1, renew_before=3600,
        )
    else:
        mode = options.mode
        if options.example_env_file:
            setup = Path(__file__).resolve().parents[1] / "deploy/setup-env.sh"
            subprocess.run(["bash", setup, options.env_file, options.example_env_file], check=True)
            if mode == "interactive" and not sys.stdin.isatty():
                mode = "fix"
        preparation = ConfigurationPreparation(options.env_file, dev=options.dev, mode=mode)
        for key, value in (
            ("SCAFFOLD_PROFILE", options.profile), ("SCAFFOLD_BACKUP_PROFILE", options.backup_profile),
        ):
            if value is not None:
                save_prod_input(key, value, path=options.env_file, replace=True)
        config, values = preparation.run()
        generate = values["LOCAL_TLS"] == "1"
        local_tls = values["HOST_INGRESS"] == "0" and (not options.dev or generate)
        tls = dict(
            host=values.get("HOST_INGRESS_HOST") or "127.0.0.1", generate=generate,
            fix=preparation.fix, directory=Path("deploy/nginx/certs"),
            days=365, renew_before=86400,
        )
    if local_tls:
        prepare_local_tls(**tls)
    if preparation is not None:
        prepare_state(options.common_env_file, options.env_file, preparation.target, fix=preparation.fix)
        if preparation.fix:
            identity = {
                "COMPOSE_PROJECT_NAME": config["name"],
                "APPLICATION_SOURCE": "checkout" if options.dev else "release",
                "REQUIRE_RELEASE_VALIDATION": "0" if options.dev else "1",
            }
            saved = read_inputs(Path(options.env_file), identity)
            for key, value in identity.items():
                if saved.get(key) != value:
                    save_prod_input(key, value, path=options.env_file, replace=True)
        if options.example_env_file and preparation.fix:
            keys = ("VERIFY_ROUTE", "HTTP_PORT", "HTTPS_PORT", "HTTPS_CA")
            defaults = read_inputs(options.example_env_file, keys)
            configured = read_inputs(options.common_env_file, keys) if options.common_env_file else {}
            configured.update(read_inputs(Path(options.env_file), keys))
            if not options.dev and values["HOST_INGRESS"] == "0":
                defaults["HTTPS_CA"] = defaults.get("HTTPS_CA") or str(tls["directory"] / "server.crt")
            for key, value in defaults.items():
                if value and not configured.get(key):
                    save_prod_input(key, value, path=options.env_file)
    else:
        prepare_state(options.common_env_file, options.env_file, "ephemeral", fix=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-f", "--env-file", required=True)
    parser.add_argument("-d", "--dev", action="store_true")
    parser.add_argument("-m", "--mode", choices=("check", "fix", "interactive", "fixture"), default="check")
    parser.add_argument("--example-env-file", type=Path)
    parser.add_argument("--common-env-file", type=Path)
    parser.add_argument("--host-ingress", choices=("0", "1"))
    parser.add_argument("--project-name")
    parser.add_argument("--profile", choices=APPLICATIONS)
    parser.add_argument("--backup-profile", choices=BACKUPS)
    options = parser.parse_args()
    if options.example_env_file and options.mode == "check":
        parser.error("--example-env-file requires a preparation mode")
    if options.mode == "fixture":
        if not options.common_env_file or not options.example_env_file:
            parser.error("Fixture preparation requires --common-env-file and --example-env-file")
        if not options.project_name:
            parser.error("Fixture preparation requires --project-name")
    elif options.host_ingress or (
        (options.profile or options.backup_profile) and (not options.dev or options.mode == "check")
    ):
        parser.error("Profile overrides require development or fixture preparation. Ingress overrides require fixture preparation.")
    try:
        run_configuration(options)
    except ConfigurationError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt):
        parser.exit(1, "Unable to prepare the private configuration\n")
    except (KeyError, TypeError, ValueError) as error:
        if options.mode == "fixture" and isinstance(error, ValueError):
            parser.exit(1, f"Fixture preparation failed: {error}\n")
        parser.exit(1, "Invalid configuration; check the private env file and Compose services\n")


if __name__ == "__main__":
    main()
