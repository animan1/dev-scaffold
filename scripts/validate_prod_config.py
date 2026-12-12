"""Validate resolved production inputs without printing their values."""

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


def validate_ingress(config, application):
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
        public = os.environ.get("HOST_INGRESS_HOST", "")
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


def run_host_command(command, privileged=False):
    if privileged and os.geteuid() != 0:
        sudo = (
            ["sudo"] if os.environ.get("PREPARE_INTERACTIVE") == "1" else ["sudo", "-n"]
        )
        command = [*sudo, "--", *command]
    print("+ " + shlex.join(command), file=sys.stderr, flush=True)
    subprocess.run(command, check=True, stdin=subprocess.DEVNULL)


def prepare_backup_group(values, *, path):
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
        run_host_command(command, privileged=True)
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
            run_host_command(command, privileged=True)
        if group.gr_gid not in {os.getgid(), *os.getgroups()}:
            print(
                f"Open a new login session to activate membership in {name}.",
                file=sys.stderr,
            )
    gid = str(group.gr_gid)
    if os.environ.get("BACKUP_RUNTIME_GID", gid) != gid:
        raise ConfigurationError(
            "BACKUP_RUNTIME_GID must match the selected BACKUP_GROUP"
        )
    if values.get("BACKUP_GROUP") != name:
        save_prod_input("BACKUP_GROUP", name, path=path)
    if values.get("BACKUP_RUNTIME_GID") != gid:
        save_prod_input("BACKUP_RUNTIME_GID", gid, path=path)
    return gid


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
    if not path or os.environ.get("PREPARE_INTERACTIVE") != "1":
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
            blank = rf'(?m)^{re.escape(name)}=[ \t]*(?:""|\'\')?[ \t]*(?=\r?$)'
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


def read_prod_inputs(*, without=None, path=None):
    # Use Compose's dotenv parsing and precedence without loading services or
    # requiring a path before the operator has had an opportunity to supply it.
    environment = dict(os.environ)
    if without:
        environment.pop(without, None)
    try:
        resolved = subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                path if path is not None else os.environ["PROD_ENV_FILE"],
                "-f",
                "-",
                "config",
                "--environment",
            ],
            input="services: {}\n",
            capture_output=True,
            text=True,
            check=True,
            env=environment,
        )
    except (OSError, subprocess.CalledProcessError):
        raise ConfigurationError("Unable to read the private production configuration") from None
    return dict(
        line.split("=", 1) for line in resolved.stdout.splitlines() if "=" in line
    )


def prepare_dev_database(path, values):
    if "DATABASE_URL" in values:
        database = urlsplit(values["DATABASE_URL"])
        if database.scheme not in ("postgres", "postgresql") or database.hostname != "db":
            raise ConfigurationError(
                "Development backups require the Compose PostgreSQL database. "
                "The configured DATABASE_URL was preserved."
            )
        return
    user, password, database = (
        quote(values.get(key) or "app", safe="")
        for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    )
    save_prod_input("DATABASE_URL", f"postgresql://{user}:{password}@db:5432/{database}", path=path)
    print("Configured DATABASE_URL for development PostgreSQL.")


def default_backup_publication_path(project):
    return str(Path.home() / ".local/share" / project / "backups-publication")


def normalize_prod_make_inputs():
    path = Path(os.environ["PROD_ENV_FILE"])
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


def prepare_tls_mode(default_ingress, default_local):
    saved = normalize_prod_make_inputs()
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
        if sys.stdin.isatty() and (name == "HOST_INGRESS" or ingress == "0"):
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
        save_prod_input(name, value, path=os.environ["PROD_ENV_FILE"])


def prepare_ingress_port():
    name = "HOST_INGRESS_PORT"
    configured = read_prod_inputs(without=name).get(name, "")
    port = os.environ.get(name) or configured
    if not port and os.environ.get("PREPARE_INTERACTIVE") == "1":
        try:
            port = input("Host ingress origin port (HOST_INGRESS_PORT) [18080]: ").strip() or "18080"
        except (EOFError, OSError, KeyboardInterrupt):
            raise ConfigurationError("Unable to read HOST_INGRESS_PORT from the terminal") from None
    if port and (not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535):
        raise ConfigurationError("HOST_INGRESS_PORT must be a TCP port from 1 to 65535")
    if port and not configured:
        save_prod_input(name, port, path=os.environ["PROD_ENV_FILE"])


def prepare_backup_path():
    values = read_prod_inputs()
    value = values.get("BACKUP_LOCAL_PATH", "")
    if value.strip():
        validate_backup_path(value)
    publication = values.get("BACKUP_PUBLICATION_PATH", "")
    if not publication.strip():
        default = (
            str(Path(value).with_name(Path(value).name + "-publication"))
            if value
            else default_backup_publication_path(Path.cwd().name)
        )
        publication = prompt_backup_input(
            "BACKUP_PUBLICATION_PATH",
            secret=False,
            default=default,
            path=os.environ["PROD_ENV_FILE"],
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
    prepare_backup_group(values, path=os.environ["PROD_ENV_FILE"])


def validate(config, application_service="backend", *, interactive=True, path=None):
    services = config["services"]
    database = services["db"]["environment"]
    application = services[application_service]["environment"]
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
    if os.environ.get("HOST_INGRESS") == "1":
        validate_ingress(config, application)
    validate_backup_inputs(config, interactive=interactive, path=path)


def validate_backup_inputs(config, *, interactive=True, path):
    services = config["services"]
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
                else:
                    raise ConfigurationError(f"Missing required backup input: {source}")


def prepare_backup_paths(config):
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
            owner = ["-g", str(gid)]
            privileged = (
                existing is not None and existing.st_uid != os.geteuid()
            ) or gid not in {os.getgid(), *os.getgroups()}
            if privileged:
                owner += ["-o", str(existing.st_uid if existing else os.getuid())]
            changes.append(["install", "-d", *owner, "-m", f"{mode:o}", str(path)])
        for command in changes:
            run_host_command(command, privileged="-o" in command)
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


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--tls-mode"]:
            prepare_tls_mode(*sys.argv[2:])
            sys.exit(0)
        if sys.argv[1:] == ["--ingress-port"]:
            prepare_ingress_port()
            sys.exit(0)
        if sys.argv[1:] == ["--backup-path"]:
            prepare_backup_path()
            sys.exit(0)
        if sys.argv[1:2] == ["--deployment-state"]:
            prepare_deployment_state(*sys.argv[2:])
            sys.exit(0)
        if sys.argv[1:2] == ["--backup-inputs"]:
            if len(sys.argv) < 3 or not sys.argv[2]:
                raise ConfigurationError("--backup-inputs requires an env file path")
            path = sys.argv[2]
            command = sys.argv[3:]
            if command:
                values = read_prod_inputs(path=path)
                profiles = os.environ.get("DEV_COMPOSE_PROFILES", "").split()
                if "backup" in profiles and os.environ.get("SCAFFOLD_BACKUP_PROFILE") != "none":
                    prepare_dev_database(path, values)
                if not values.get("BACKUP_PUBLICATION_PATH", "").strip():
                    publication = default_backup_publication_path(os.environ["DEV_COMPOSE_PROJECT"])
                    save_prod_input("BACKUP_PUBLICATION_PATH", publication, path=path)
                try:
                    config = json.loads(subprocess.check_output(command, text=True))
                except subprocess.CalledProcessError:
                    sys.exit("Unable to resolve the development Compose configuration")
            else:
                config = json.load(sys.stdin)
            validate_backup_inputs(config, path=path)
            if command and "backup" in config["services"]:
                values["COMPOSE_PROJECT_NAME"] = os.environ["DEV_COMPOSE_PROJECT"]
                gid = prepare_backup_group(values, path=path)
                backup = config["services"]["backup"]
                uid = backup["user"].split(":")[0]
                backup["user"] = f"{uid}:{gid}"
                prepare_backup_paths(config)
            sys.exit(0)
        config = json.load(sys.stdin)
        if sys.argv[1:2] == ["--host-ingress"]:
            validate_ingress(config, config["services"][sys.argv[2]]["environment"])
            sys.exit(0)
        validate(
            config,
            sys.argv[1] if len(sys.argv) > 1 else "backend",
            path=os.environ.get("PROD_ENV_FILE"),
        )
        prepare_backup_paths(config)
    except ConfigurationError as error:
        sys.exit(str(error))
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt):
        sys.exit("Host backup group preparation requires administrator privileges")
    except (IndexError, KeyError, TypeError, json.JSONDecodeError):
        sys.exit("Invalid production configuration; check the private input file")
    except ValueError:
        sys.exit("Invalid production input: DATABASE_URL")
    print("Production application/database inputs valid")
