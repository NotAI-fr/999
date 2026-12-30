"""Which lyric line belongs to a moment of a song."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

from .engine import parse_synced_lyrics
from .word_timing import WORD_MODE_LINE, site_synced_lines, strip_word_stamps


@dataclass(frozen=True, slots=True)
class LyricTimeline:
    """Timed lines in order. Empty when a song has no usable timed lyrics."""

    lines: tuple[tuple[str, int], ...] = ()

    def line_at(self, seconds: float) -> str | None:
        """The line being sung, or None before the first one."""

        index = bisect_right(self.lines, round(seconds * 1000), key=lambda line: line[1])
        return self.lines[index - 1][0] if index else None


def site_timeline(synced_lyrics: str | None, word_mode: str = WORD_MODE_LINE) -> LyricTimeline:
    """The lines that 999 would save as ``.lrc``, without any word stamps."""

    lines = site_synced_lines(parse_synced_lyrics(synced_lyrics or ""), word_mode)
    shown = ((strip_word_stamps(text), milliseconds) for text, milliseconds in lines)
    return LyricTimeline(tuple((text, milliseconds) for text, milliseconds in shown if text))
