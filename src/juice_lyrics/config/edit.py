"""Change one option in ``config.toml`` and leave the rest of the file alone."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from .defaults import OPTIONS, _toml_value, _write_atomic, default_config_text
from .settings import CONFIG_FILE


def save_option(key: str, value: object, path: Path = CONFIG_FILE) -> None:
    """Write ``key = value``. Comments, order and other options stay as they are.

    Raises RuntimeError, without touching the file, when the result would not be
    the old configuration with only this option changed.
    """

    if key not in {name for name, _, _ in OPTIONS}:
        raise ValueError(f"Unknown option: {key}")
    # Written through a link, so a config kept in a dotfiles folder stays linked.
    path = Path(path).resolve()
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else default_config_text()
        before = tomllib.loads(text)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Could not read {path}: {exc}") from exc

    changed = _with_option(text, key, f"{key} = {_toml_value(value)}")
    try:
        after = tomllib.loads(changed)
        expected = tomllib.loads(f"{key} = {_toml_value(value)}")[key]
    except ValueError as exc:
        raise RuntimeError(f"Could not change {key} in {path}. Change it in the file itself.") from exc
    if after != {**before, key: expected}:
        raise RuntimeError(f"Could not change {key} in {path}. Change it in the file itself.")
    mode = path.stat().st_mode if path.exists() else None
    try:
        _write_atomic(path, changed)
        if mode is not None:
            path.chmod(mode & 0o777)
    except OSError as exc:
        raise RuntimeError(f"Could not write {path}: {exc}") from exc


def _with_option(text: str, key: str, line: str) -> str:
    lines = text.splitlines()
    # Options belong above the first table; 999 itself writes no tables.
    end = next((number for number, old in enumerate(lines) if re.match(r"\s*\[", old)), len(lines))
    for pattern in (rf"\s*{key}\s*=", rf"#\s*{key}\s*="):
        for number in range(end):
            if re.match(pattern, lines[number]):
                lines[number] = line
                return "\n".join(lines) + "\n"
    lines.insert(end, line)
    return "\n".join(lines) + "\n"
