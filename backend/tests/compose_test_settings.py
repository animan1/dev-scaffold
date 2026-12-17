from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def compose_test_settings(root: Path, *arguments: str) -> Iterator[list[str]]:
    """Give Make and the resolver the same profile configuration in a test checkout."""
    keys = {"SCAFFOLD_PROFILE", "SCAFFOLD_BACKUP_PROFILE", "HOST_INGRESS", "MONITORING"}
    overrides = dict(
        argument.split("=", 1) for argument in arguments if argument.split("=")[0] in keys
    )
    if not overrides or any(argument.startswith("COMMON_ENV_FILE=") for argument in arguments):
        yield list(arguments)
        return
    with TemporaryDirectory() as directory:
        common = Path(directory) / "deploy/.env.common"
        common.parent.mkdir()
        defaults = (root / "deploy/.env.common").read_text().splitlines()
        common.write_text(
            "\n".join(line for line in defaults if line.partition("=")[0] not in overrides)
            + "\n"
            + "".join(f"{key}={value}\n" for key, value in overrides.items())
        )
        yield [f"COMMON_ENV_FILE={common}", *arguments]
