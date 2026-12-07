"""Recognise word-for-word (karaoke) lyrics and reduce them to line timing.

The catalogue has started publishing ``synced_lyrics`` with a timestamp per
word, either inline (enhanced LRC: ``[00:12.30] <00:12.30> I <00:12.55> got``)
or as further ``[mm:ss.xx]`` stamps inside a line. Many players, including
David's, cannot show that, so 999 writes line timing unless the user opts in
with ``word_lyrics = "word"`` in config.toml or picks such an update by hand.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

WORD_MODE_LINE = "line"
WORD_MODE_WORD = "word"
WORD_MODES = (WORD_MODE_LINE, WORD_MODE_WORD)

# A timestamp that sits inside a line's text rather than at its start.
INLINE_STAMP = re.compile(r"<\d+:\d{2}(?:[.:]\d{1,3})?>|\[\d+:\d{2}(?:[.:]\d{1,3})?\]")
_SPACES = re.compile(r"\s{2,}")

# One timed line per word: long songs where almost every line is one word.
_WORD_LINES_MIN = 40
_WORD_LINES_SHARE = 0.8


def _texts(lines: Iterable[tuple[str, int]] | Iterable[str]) -> list[str]:
    texts = []
    for line in lines:
        text = line[0] if isinstance(line, tuple) else line
        text = str(text).strip()
        if text:
            texts.append(text)
    return texts


def has_inline_word_stamps(lines: Iterable[tuple[str, int]] | Iterable[str]) -> bool:
    texts = _texts(lines)
    stamped = sum(bool(INLINE_STAMP.search(text)) for text in texts)
    return bool(texts) and stamped >= max(1, len(texts) // 4)


def is_word_timed(lines: Iterable[tuple[str, int]] | Iterable[str]) -> bool:
    """True for word-for-word lyrics in either supported notation."""

    texts = _texts(lines)
    if not texts:
        return False
    if has_inline_word_stamps(texts):
        return True
    single = sum(len(text.split()) == 1 for text in texts)
    return len(texts) >= _WORD_LINES_MIN and single / len(texts) >= _WORD_LINES_SHARE


def strip_word_stamps(text: str) -> str:
    return _SPACES.sub(" ", INLINE_STAMP.sub(" ", text)).strip()


def to_line_synced(lines: Sequence[tuple[str, int]]) -> tuple[tuple[str, int], ...] | None:
    """Line-timed copy of word-timed lyrics, or None when lines can't be rebuilt.

    Inline per-word stamps are dropped and each line keeps its own start time.
    Lyrics written one word per line carry no line breaks to rebuild, so they
    return None.
    """

    result = tuple((strip_word_stamps(text), ms) for text, ms in lines)
    result = tuple((text, ms) for text, ms in result if text)
    if not result or is_word_timed(result):
        return None
    return result


def normalize_word_mode(value: Any) -> str:
    text = str(value or "").strip().casefold()
    return text if text in WORD_MODES else WORD_MODE_LINE


def site_synced_lines(
    synced: Sequence[tuple[str, int]], word_mode: str = WORD_MODE_LINE
) -> tuple[tuple[str, int], ...]:
    """What 999 writes for a catalogue's parsed ``synced_lyrics``.

    In line mode, word-timed lyrics become line-timed. When that is impossible
    (one word per line) they are left out, so no .lrc is written and existing
    line-synced files are kept; plain lyrics are still embedded.
    """

    lines = tuple(synced)
    if normalize_word_mode(word_mode) == WORD_MODE_WORD or not is_word_timed(lines):
        return lines
    return to_line_synced(lines) or ()

