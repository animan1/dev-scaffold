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


def save_prod_input(name, value, *, path):
    # Compose double-quoted dotenv values support JSON escapes and $$ for a
    # literal dollar. Keep existing configuration bytes and credentials intact.
    if name in ("HOST_INGRESS", "LOCAL_TLS", "HOST_INGRESS_PORT"):
        encoded = value
    else:
        encoded = json.dumps(value.replace("$", "$$"), ensure_ascii=False)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "r+", encoding="utf-8", newline="") as private:
            original = private.read()
            assignment = f"{name}={encoded}"
            blank = rf"""(?m)^{re.escape(name)}=[ \t]*(?:""|'')?[ \t]*(?=\r?$)"""
            updated, replacements = re.subn(blank, lambda _: assignment, original, count=1)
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
        if separator and key in ("HOST_INGRESS", "LOCAL_TLS", "HOST_INGRESS_PORT"):
            match = re.fullmatch(r"""\s*(['"]?)([0-9]+)\1(\s*(?:\#[^\r\n]*)?\s*)""", value)
            if match:
                saved[key] = match[2]
                comment = match[3].strip()
                if comment:
                    normalized.append(f"{comment}\n")
                line = f"{key}={match[2]}\n"
            elif key != "HOST_INGRESS_PORT":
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


def prepare_ingress_port(*, path, port="", fix=True, interactive=False):
    name = "HOST_INGRESS_PORT"
    configured = port
    if fix and not port and interactive:
        try:
            port = input("Host ingress origin port (HOST_INGRESS_PORT) [18080]: ").strip() or "18080"
        except (EOFError, OSError, KeyboardInterrupt):
            raise ConfigurationError("Unable to read HOST_INGRESS_PORT from the terminal") from None
    if port and (not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535):
        raise ConfigurationError("HOST_INGRESS_PORT must be a TCP port from 1 to 65535")
    if fix and port and not configured:
        save_prod_input(name, port, path=path)


def prepare_local_tls(host, *, generate, fix, directory, days, renew_before):
    key, certificate = directory / "server.key", directory / "server.crt"
    check = ["openssl", "x509", "-in", str(certificate), "-noout", "-checkend"]
    seconds = str(renew_before if fix and generate else 0)
    if key.is_file() and subprocess.run(
        [*check, seconds], capture_output=True, check=False
    ).returncode == 0:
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


def deployment_state_path(directory, project, environment="prod"):
    base = Path(directory)
    if not base.is_absolute() or base.resolve().is_relative_to(Path.cwd().resolve()):
        raise ConfigurationError(
            "DEPLOYMENT_STATE_DIR must be absolute and outside the checkout"
        )
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        raise ConfigurationError("Deployment state needs a valid Compose project name")
    project_dir = base.resolve() / project
    if environment not in ("prod", "ephemeral"):
        raise ConfigurationError("Invalid deployment state environment")
    state = project_dir / environment
    if project_dir.is_symlink() or state.is_symlink():
        raise ConfigurationError("Deployment state project and environment must be directories")
    return state


def prepare_deployment_state(directory, project, environment="prod"):
    state = deployment_state_path(directory, project, environment)
    try:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise ConfigurationError("Unable to prepare the deployment state directory") from None
    verify_deployment_state(state)
    label = "Production" if environment == "prod" else "Ephemeral"
    print(f"{label} deployment state directory ready: {state}")


def verify_deployment_state(state):
    try:
        info = state.stat()
    except FileNotFoundError:
        raise ConfigurationError(
            "Deployment state is missing. Run make prepare-prod first."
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
        selected = make_config("profiles", self.env_file_setting)["selected"]
        return selected["backup"] != "none" and (
            not self.dev or "backup" in values.get("DEV_COMPOSE_PROFILES", "").split()
        )

    def validate_ingress_inputs(self, values):
        ingress = values.get("HOST_INGRESS", "0" if self.dev else "1")
        local_tls = values.get("LOCAL_TLS", "0")
        port = values.get("HOST_INGRESS_PORT", "")
        if ingress not in ("0", "1") or local_tls not in ("0", "1"):
            raise ConfigurationError("HOST_INGRESS and LOCAL_TLS must be 0 or 1")
        if self.fix:
            saved = prepare_tls_mode(
                ingress, local_tls, path=self.path, interactive=self.interactive
            )
            values.update(saved)
            port = saved.get("HOST_INGRESS_PORT", "")
        if values.get("HOST_INGRESS", ingress) == "1":
            prepare_ingress_port(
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
        local_tls = values["LOCAL_TLS"]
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
        if ingress == "0" and (not self.dev or local_tls == "1"):
            prepare_local_tls(
                public_host or "127.0.0.1", generate=local_tls == "1", fix=self.fix,
                directory=Path("deploy/nginx/certs"), days=365, renew_before=86400,
            )
        if self.dev:
            return
        directory = values.get("DEPLOYMENT_STATE_DIR") or str(
            Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state")
            / "dev-scaffold"
        )
        project = config["name"].removesuffix("-prod")
        if self.fix:
            prepare_deployment_state(directory, project)
        else:
            verify_deployment_state(deployment_state_path(directory, project))

    def run(self):
        values = read_prod_inputs(self.path)
        backup = self.backup_enabled(values)
        config = self.validate_settings(values, backup=backup)
        if self.dev and self.fix and not backup and not values.get("BACKUP_PUBLICATION_PATH", "").strip():
            publication = Path.home() / ".local/share" / config["name"] / "backups-publication"
            save_prod_input("BACKUP_PUBLICATION_PATH", str(publication), path=self.path)
        self.prepare_environment(config, values, backup=backup)


def prepare_fixture(options):
    from lifecycle_config import (
        load_inputs, read_inputs, require_input, require_port, write_inputs,
    )
    from profile_metadata import APPLICATIONS, BACKUPS

    path = Path(options.env_file).absolute()
    publication = path.parent / "publication"
    certs = path.parent / "certs"
    common, fixture = options.common_env_file, options.fixture_env_file
    keys = (
        "HOST_INGRESS", "HOST_INGRESS_HOST", "HTTP_PORT", "HTTPS_PORT",
        "VERIFY_ROUTE", "DJANGO_SECRET_KEY",
        "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "BACKUP_PASSWORD",
    )
    inputs = load_inputs(common, fixture, keys)
    if options.host_ingress is not None:
        inputs["HOST_INGRESS"] = options.host_ingress
    for key in keys:
        require_input(inputs, key, common, fixture)
    profile_keys = ("SCAFFOLD_PROFILE", "SCAFFOLD_BACKUP_PROFILE")
    defaults = read_inputs(common, profile_keys)
    profile = options.profile or require_input(defaults, profile_keys[0], common)
    backup = options.backup_profile or require_input(defaults, profile_keys[1], common)
    if profile not in APPLICATIONS or backup not in BACKUPS:
        raise ConfigurationError("Unknown scaffold application or backup profile")
    host = inputs["HOST_INGRESS_HOST"]
    ingress = inputs["HOST_INGRESS"]
    if ingress not in ("0", "1"):
        raise ConfigurationError("HOST_INGRESS must be 0 or 1")
    user, password, database = (
        quote(inputs[key], safe="") for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    )
    http_port = require_port(inputs["HTTP_PORT"], "HTTP_PORT")
    https_port = require_port(inputs["HTTPS_PORT"], "HTTPS_PORT")
    values = {
        **inputs,
        "SCAFFOLD_PROFILE": profile,
        "SCAFFOLD_BACKUP_PROFILE": backup,
        "COMPOSE_PROJECT_NAME": options.project_name,
        "HOST_INGRESS_PORT": http_port,
        "PROD_HTTPS_PORT": https_port,
        "INGRESS_CERTS_PATH": certs,
        "PROD_ENV_FILE": path,
        "HTTPS_CA": certs / "server.crt",
        "RELEASE_FILE": options.release_file,
        "DJANGO_ALLOWED_HOSTS": f"localhost,127.0.0.1,{host}",
        "DJANGO_CSRF_TRUSTED_ORIGINS": f"https://{host}",
        "DATABASE_URL": f"postgresql://{user}:{password}@db:5432/{database}",
        "BACKUP_PUBLICATION_PATH": publication,
        "BACKUP_RUNTIME_GID": os.getgid(),
    }
    publication.mkdir(parents=True, exist_ok=True)
    publication.chmod(0o2770)
    prepare_local_tls(host, generate=True, fix=True, directory=certs, days=1, renew_before=3600)
    write_inputs(path, values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-f", "--env-file", required=True)
    parser.add_argument("-d", "--dev", action="store_true")
    parser.add_argument(
        "-m", "--mode", choices=("check", "fix", "interactive", "prepare"), default="check",
    )
    templates = parser.add_mutually_exclusive_group()
    templates.add_argument("--template", type=Path)
    templates.add_argument("--fixture-env-file", type=Path)
    parser.add_argument("--common-env-file", type=Path)
    parser.add_argument("--host-ingress", choices=("0", "1"))
    parser.add_argument("--release-file", type=Path)
    parser.add_argument("--project-name")
    parser.add_argument("--profile")
    parser.add_argument("--backup-profile")
    options = parser.parse_args()
    if options.mode == "prepare" and not (options.template or options.fixture_env_file):
        parser.error("Preparation requires --template or --fixture-env-file")
    if options.mode != "prepare" and (options.template or options.fixture_env_file):
        parser.error("Template and fixture inputs require --mode prepare")
    if options.fixture_env_file:
        if not options.common_env_file or not options.release_file:
            parser.error("Fixture preparation requires --common-env-file and --release-file")
        if not options.project_name:
            parser.error("Fixture preparation requires --project-name")
        try:
            prepare_fixture(options)
        except (ConfigurationError, ValueError, OSError, subprocess.CalledProcessError) as error:
            parser.exit(1, f"Fixture preparation failed: {error}\n")
        return
    if options.profile or options.backup_profile or options.host_ingress is not None:
        parser.error("Fixture overrides require --fixture-env-file")
    try:
        mode = options.mode
        if options.template:
            setup = Path(__file__).resolve().parents[1] / "deploy/setup-env.sh"
            subprocess.run(["bash", setup, options.env_file, options.template], check=True)
            mode = "interactive" if sys.stdin.isatty() else "fix"
        ConfigurationPreparation(options.env_file, dev=options.dev, mode=mode).run()
    except ConfigurationError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt):
        parser.exit(1, "Unable to prepare the private configuration\n")
    except (KeyError, TypeError, ValueError):
        parser.exit(1, "Invalid configuration; check the private env file and Compose services\n")


if __name__ == "__main__":
    main()
