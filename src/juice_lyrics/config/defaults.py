"""The default ``config.toml``: every option 999 reads, with its default value.

The file is generated from the defaults in :mod:`.settings`, so it can never
drift from what the app actually uses. Each option is written commented out:
the app behaves exactly as with no config at all, and future changes to a
built-in default still reach users who never edited that option. To change
one, remove the leading ``#`` and edit the value.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from .settings import (
    CONFIG_FILE,
    DEFAULT_API_BASE,
    DEFAULT_CACHE_TTL_HOURS,
    DEFAULT_DELAY,
    DEFAULT_DURATION_TOLERANCE,
    DEFAULT_MUSIC_DIR,
    DEFAULT_TIMEOUT,
)

# (key, default value, explanation). Keep in step with cli.load_settings.
OPTIONS: tuple[tuple[str, object, str], ...] = (
    (
        "music_dir",
        DEFAULT_MUSIC_DIR,
        "Folder that holds your music. Downloads are saved here and Library\n"
        "scans it. `~` is expanded. Overridden by --path.",
    ),
    (
        "word_lyrics",
        "line",
        'Word-for-word (karaoke) lyrics from the site: "line" writes them with\n'
        'line timing only (works in every player); "word" keeps per-word timing.',
    ),
    (
        "icons",
        "nerd",
        'Icons beside song titles: "nerd" needs a Nerd Font in your terminal;\n'
        '"plain" works with any font. Use it when you see boxes instead of icons.',
    ),
    (
        "colors",
        "terminal",
        'Colours: "terminal" follows your terminal; "dark" and "light" are\n'
        "999's own.",
    ),
    (
        "start_downloads",
        True,
        "Whether `a` downloads straight away. With false, songs wait in\n"
        "Downloads until you start them.",
    ),
    ("ask_above_mb", 500, "Ask before downloading more than this many megabytes. 0 never asks."),
    (
        "check_lyrics",
        "daily",
        'How often 999 looks for corrected lyrics by itself when it starts:\n'
        '"daily", "weekly" or "never". Nothing is changed until you say so.',
    ),
    (
        "duration_tolerance",
        DEFAULT_DURATION_TOLERANCE,
        "Seconds a local file's length may differ from the catalogue copy and\n"
        "still count as the same recording.",
    ),
    (
        "api_base",
        DEFAULT_API_BASE,
        "Catalogue API address. Overridden by --api-base.",
    ),
    ("timeout", DEFAULT_TIMEOUT, "Seconds to wait for one API request."),
    ("delay", DEFAULT_DELAY, "Seconds to pause between API requests."),
    ("cache_ttl_hours", DEFAULT_CACHE_TTL_HOURS, "Hours to reuse cached catalogue answers."),
)


def _toml_value(value: object) -> str:
    if isinstance(value, Path):
        home = Path.home()
        try:
            value = "~/" + value.relative_to(home).as_posix()
        except ValueError:
            value = str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    # A JSON string is a valid TOML basic string.
    return json.dumps(str(value), ensure_ascii=False)


def default_config_text() -> str:
    lines = [
        "# 999 configuration",
        "#",
        "# Every option 999 reads is listed below with its built-in default.",
        "# Lines starting with # are ignored. To change an option, remove the",
        "# leading # and edit the value. Delete this file to start over; 999",
        "# writes a fresh one on its next start (or run `999 config init`).",
    ]
    for key, value, explanation in OPTIONS:
        lines.append("")
        lines.extend("# " + line for line in explanation.splitlines())
        lines.append(f"# {key} = {_toml_value(value)}")
    return "\n".join(lines) + "\n"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_default_config(path: Path = CONFIG_FILE, *, force: bool = False) -> Path | None:
    """Write the default config. Returns the backup of a replaced file, if any.

    An existing config is never touched without ``force``; with it, the old
    file is first copied to ``config.toml.bak-<timestamp>``.
    """

    path = Path(path)
    backup: Path | None = None
    if path.exists():
        if not force:
            raise RuntimeError(f"Config already exists: {path} (use --force to replace it)")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        backup.write_bytes(path.read_bytes())
    _write_atomic(path, default_config_text())
    return backup


def ensure_default_config(path: Path = CONFIG_FILE) -> bool:
    """Create the default config on first run. True if a file was created.

    Never replaces an existing file, and never fails the command: if the
    config folder is not writable, 999 simply runs on built-in defaults.
    """

    path = Path(path)
    try:
        if path.exists() or path.is_symlink():
            return False
        _write_atomic(path, default_config_text())
        return True
    except OSError:
        return False
