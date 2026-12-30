"""How corrected lyrics from the site are described. Used by the New lyrics list."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from rich.text import Text

from ...services.lyrics_updates import LyricsApplyResult, LyricsUpdate, LyricsUpdateKind, LyricsUpdateReport

_MOST_CHANGES = 60


def lines(count: int) -> str:
    return f"{count} line{'s' if count != 1 else ''}"


def label(update: LyricsUpdate) -> str:
    """What is new, in a few words."""

    if update.kind is LyricsUpdateKind.ADDED:
        return "Lyrics added"
    if update.kind is LyricsUpdateKind.SYNCED:
        return "Now synced"
    if update.kind is LyricsUpdateKind.WORD_TIMED:
        return "Word for word"
    if update.kind is LyricsUpdateKind.TIMING:
        return "Better timing"
    return f"{lines(max(update.lines_added, update.lines_removed))} corrected"


def changes(diff: tuple[str, ...]) -> list[tuple[list[str], list[str]]]:
    """The lines on disk next to the lines on the site that replace them."""

    found: list[tuple[list[str], list[str]]] = []
    fresh = True
    for line in diff:
        sign, words = line[:1], line[1:]
        if sign not in {"-", "+"} or line.startswith("@@"):
            fresh = True
            continue
        if fresh or (sign == "-" and found[-1][1]):
            found.append(([], []))
            fresh = False
        found[-1][sign == "+"].append(words)
    return found


def describe(update: LyricsUpdate, colors: Mapping[str, str]) -> Text:
    """The changes in full, for the panel beside the list."""

    faint = colors["faint"]
    text = Text().append(update.title, "bold").append(f"\n{label(update)}", faint)
    if update.kind is LyricsUpdateKind.WORD_TIMED:
        text.append(
            "\n\nThe site now times every word. Yours are timed line by line, with the same words. "
            "Many players cannot show this, so 999 only takes it when you tick the song."
        )
    elif update.kind is LyricsUpdateKind.TIMING:
        text.append(f"\n\nThe words are the same. {lines(update.timing_changes)} moved in time.")
    elif update.replaces_word_timing:
        text.append("\n\nYour .lrc file times every word. The new one times every line.")
    shown = changes(update.diff)
    for old, new in shown[:_MOST_CHANGES]:
        for heading, words in (("Yours", old), ("On the site", new)):
            if words:
                text.append(f"\n\n{heading}", faint)
                for line in words:
                    text.append("\n" + (line.strip() or "(empty line)"))
        text.append("\n")
    if len(shown) > _MOST_CHANGES:
        text.append(f"\n\nand {len(shown) - _MOST_CHANGES} more changes", faint)
    return text.append("\n\nYour files are backed up first, so you can go back.", faint)


def unchecked(report: LyricsUpdateReport) -> str:
    """The songs that were left alone, and why."""

    left = [f"{skipped.reference}\n  {skipped.reason}" for skipped in report.skipped]
    left += [
        f"{update.reference}\n  {update.error or 'the site no longer has this song'}"
        for update in report.updates
        if update.kind in {LyricsUpdateKind.FAILED, LyricsUpdateKind.NOT_IN_CATALOGUE}
    ]
    return "\n\n".join(left)


def result_message(result: LyricsApplyResult) -> str:
    message = f"Updated the lyrics of {result.updated} song{'s' if result.updated != 1 else ''}"
    if result.failed:
        problem = next(item for item in result.items if not item.updated)
        message += f" · {result.failed} not updated, {Path(problem.path).stem}: {problem.message}"
    return message
