"""Load the common settings and one selected private file."""

import shlex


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


def load_inputs(common, private, keys, overrides):
    values = read_inputs(common, keys)
    if private.exists():
        values.update(read_inputs(private, keys))
    values.update({key: value for key, value in overrides.items() if value is not None})
    return values


def require_input(values, key, *paths):
    value = values.get(key)
    if not value:
        locations = " and ".join(map(str, paths))
        raise ValueError(f"Missing {key}. Checked {locations}.")
    return value


def require_port(value, key):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError(f"{key} must be a TCP port from 1 to 65535")
    return int(value)
