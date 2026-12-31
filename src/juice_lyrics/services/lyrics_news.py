"""Remember when the lyrics were last compared with the site, and what came out.

This only holds a number for Home. The songs themselves are always compared again
before anything is updated, so the file can be deleted at any time.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..config.defaults import _write_atomic
from ..config.settings import CACHE_DIR, Settings
from .lyrics_updates import LyricsUpdateKind, LyricsUpdateReport
from .song_memory import Stopped, remember_site_lyrics

NEWS_FILE = CACHE_DIR / "lyrics-news-v1.json"
_EVERY = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}


@dataclass(frozen=True, slots=True)
class LyricsNews:
    songs: int
    checked_at: datetime


def read_news(settings: Settings, path: Path = NEWS_FILE) -> LyricsNews | None:
    """The last result for this music folder, or None."""

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data["music_dir"] != str(settings.music_dir):
            return None
        checked_at = datetime.fromisoformat(data["checked_at"])
        if checked_at.tzinfo is None:
            return None
        return LyricsNews(max(0, int(data["songs"])), checked_at)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_news(settings: Settings, songs: int, *, checked: bool = True, path: Path = NEWS_FILE) -> LyricsNews:
    """Keep the number of songs with new lyrics. ``checked=False`` keeps the time."""

    before = None if checked else read_news(settings, path)
    news = LyricsNews(songs, before.checked_at if before else datetime.now(timezone.utc))
    try:
        _write_atomic(Path(path), json.dumps({
            "music_dir": str(settings.music_dir), "songs": news.songs, "checked_at": news.checked_at.isoformat(),
        }))
    except OSError:
        pass  # Without it 999 only asks the site again next time.
    return news


def check_is_due(settings: Settings, news: LyricsNews | None) -> bool:
    """Whether Home should compare the lyrics by itself now."""

    every = _EVERY.get(settings.check_lyrics)
    if every is None:
        return False
    # A clock that was set back must not stop the checks.
    return news is None or not timedelta(0) <= datetime.now(timezone.utc) - news.checked_at < every


def run_check(
    provider: Callable[..., LyricsUpdateReport],
    settings: Settings,
    snapshot: Any,
    progress: Callable[[str, int, int], None],
    stopped: Callable[[], bool],
) -> LyricsUpdateReport | None:
    """Compare with the site, or give up with None as soon as ``stopped`` says so.

    Without this, closing 999 would wait until the whole catalogue was read.
    """

    def tell(stage: str, index: int, total: int) -> None:
        if stopped():
            raise Stopped
        progress(stage, index, total)

    try:
        report = provider(settings, snapshot=snapshot, progress=tell)
    except Stopped:
        return None
    try:
        remember_site_lyrics(settings, (
            update.path for update in report.updates if update.kind is LyricsUpdateKind.CURRENT
        ))
    except OSError:
        pass  # Only later edits of these .lrc files would go unnoticed.
    return report
