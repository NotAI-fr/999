from __future__ import annotations

import os
from pathlib import Path
from dataclasses import dataclass

from ..identity import LEGACY_STORAGE_NAMESPACE, STORAGE_NAMESPACE

# Compatibility alias for older imports. This identifies persisted storage,
# not the user-facing product or command name.
APP_NAME = STORAGE_NAMESPACE
DEFAULT_API_BASE = "https://juicewrldapi.com/juicewrld"
DEFAULT_MUSIC_DIR = Path.home() / "Music" / "Juice WRLD" / "Unreleased"
DEFAULT_TIMEOUT = 20
DEFAULT_DELAY = 0.15
DEFAULT_DURATION_TOLERANCE = 3.0
DEFAULT_CACHE_TTL_HOURS = 24
DEFAULT_LYRICS_DIR = Path.home() / "Music" / "lyrics"
# Historical compatibility values only; neither controls current LRC output.
LEGACY_IMPLICIT_LYRICS_DIR = Path.home() / "Music" / "Juice WRLD" / "lyrics"


def xdg_dir(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser() if value else fallback

CONFIG_HOME = xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config")
CACHE_HOME = xdg_dir("XDG_CACHE_HOME", Path.home() / ".cache")
DATA_HOME = xdg_dir("XDG_DATA_HOME", Path.home() / ".local" / "share")


def storage_dir(base: Path) -> Path:
    """Return the 999 folder under one XDG base, adopting legacy data once.

    Before the rename, data lived under ``juice-lyrics``. When only that folder
    exists it is renamed in place (same parent, so nothing is copied or
    deleted) and a ``juice-lyrics`` symlink is left pointing at the new folder,
    so any path recorded under the old name still resolves. If the rename is
    not possible, the legacy folder keeps being used unchanged.
    """

    current = base / STORAGE_NAMESPACE
    legacy = base / LEGACY_STORAGE_NAMESPACE
    if current.exists() or current.is_symlink():
        return current
    if legacy.is_symlink() or not legacy.is_dir():
        return current
    try:
        os.rename(legacy, current)
    except OSError:
        # Another 999 process may have just migrated it; otherwise keep using
        # the legacy folder exactly as it is.
        if current.is_dir():
            return current
        return legacy
    try:
        legacy.symlink_to(STORAGE_NAMESPACE, target_is_directory=True)
    except OSError:
        pass
    return current


CONFIG_DIR = storage_dir(CONFIG_HOME)
CONFIG_FILE = CONFIG_DIR / "config.toml"
CACHE_DIR = storage_dir(CACHE_HOME)
LYRICS_SEARCH_INDEX = CACHE_DIR / "lyrics-search-index-v1.json"
DATA_DIR = storage_dir(DATA_HOME)
BACKUP_DIR = DATA_DIR / "backups"
STATE_FILE = DATA_DIR / "state.json"
ACQUISITION_JOBS_FILE = DATA_DIR / "acquisition_jobs.json"
DEFAULT_RMPC_CONFIG = CONFIG_HOME / "rmpc" / "config.ron"

# The options with a fixed set of values.
CHOICES = {
    "icons": ("nerd", "plain"),
    "colors": ("terminal", "dark", "light"),
    "check_lyrics": ("daily", "weekly", "never"),
}


@dataclass
class Settings:
    music_dir: Path = DEFAULT_MUSIC_DIR
    lyrics_dir: Path = DEFAULT_LYRICS_DIR
    api_base: str = DEFAULT_API_BASE
    timeout: int = DEFAULT_TIMEOUT
    delay: float = DEFAULT_DELAY
    duration_tolerance: float = DEFAULT_DURATION_TOLERANCE
    cache_ttl_hours: float = DEFAULT_CACHE_TTL_HOURS
    # Word-for-word (karaoke) lyrics from the site: "line" writes them with
    # line timing only; "word" keeps the per-word timestamps.
    word_lyrics: str = "line"
    # Signs in lists: "nerd" needs a Nerd Font in the terminal, "plain" does not.
    icons: str = "nerd"
    # "terminal" follows the terminal's colours; "dark" and "light" are fixed.
    colors: str = "terminal"
    # Whether a in Browse downloads at once, or only puts songs in Downloads.
    start_downloads: bool = True
    # Ask before a download above this many megabytes. 0 never asks.
    ask_above_mb: int = 500
    # How often Home compares the lyrics with the site: "daily", "weekly", "never".
    check_lyrics: str = "daily"
    # Deprecated compatibility field. New LRC output is always beside audio.
    lyrics_dir_explicit: bool = False

    @property
    def songs_endpoint(self) -> str:
        return self.api_base.rstrip("/") + "/songs/"


def resolve_lyrics_dir(
    settings: Settings,
    *,
    explicit_override: str | Path | None = None,
) -> Path:
    """Resolve the deprecated centralized directory for compatibility tools.

    Current acquisition, sync, retry, and status paths must not call this
    helper. New external lyrics are derived from the finalized audio path.
    """

    if explicit_override is not None:
        return Path(explicit_override).expanduser()
    resolved = Path(settings.lyrics_dir).expanduser()
    if (
        resolved == LEGACY_IMPLICIT_LYRICS_DIR
        and not settings.lyrics_dir_explicit
    ):
        return DEFAULT_LYRICS_DIR
    return resolved
