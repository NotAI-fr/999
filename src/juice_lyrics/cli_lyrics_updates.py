"""``999 lyrics-updates``: check the whole library for corrected lyrics."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config.settings import Settings
from .services.lyrics_updates import (
    LyricsUpdate,
    LyricsUpdateKind,
    apply_lyrics_updates,
    check_lyrics_updates,
)

_KIND_LABEL = {
    LyricsUpdateKind.CHANGED: "lyrics changed",
    LyricsUpdateKind.TIMING: "timing fixed",
    LyricsUpdateKind.ADDED: "lyrics added",
    LyricsUpdateKind.SYNCED: "now synced",
    LyricsUpdateKind.WORD_TIMED: "word-for-word available",
}


def add_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser(
        "lyrics-updates",
        help="Check library files for lyrics the site has corrected, added or synced.",
    )
    parser.add_argument("--diff", action="store_true", help="Show the line-by-line changes for each update.")
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="TEXT",
        help="Limit to songs whose title or path contains TEXT (repeatable).",
    )
    parser.add_argument("--apply", action="store_true", help="Write the updates (backups are made first).")
    parser.add_argument("--yes", action="store_true", help="With --apply, do not ask for confirmation.")
    parser.add_argument(
        "--word",
        action="store_true",
        help="Also write word-for-word lyrics over line-synced .lrc files (skipped by default; many players can't show them).",
    )
    parser.add_argument(
        "--skipped",
        action="store_true",
        help="List the songs that could not be recognised in the catalogue, with the reason for each.",
    )


def _progress(enabled: bool):
    if not enabled:
        return None

    def report(stage: str, index: int, total: int) -> None:
        counter = f" {index}/{total}" if total else ""
        sys.stderr.write(f"\r\033[2K{stage}{counter}")
        sys.stderr.flush()

    return report


def _matches(update: LyricsUpdate, filters: list[str]) -> bool:
    if not filters:
        return True
    haystack = f"{update.title} {update.reference}".casefold()
    return any(value.casefold() in haystack for value in filters)


def _matches_text(text: str, filters: list[str]) -> bool:
    return not filters or any(value.casefold() in text.casefold() for value in filters)


def _home(path: object) -> str:
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text.startswith(home + "/") else text


def command_lyrics_updates(args: argparse.Namespace, settings: Settings, use_color: bool) -> int:
    interactive = sys.stderr.isatty()
    report = check_lyrics_updates(settings, progress=_progress(interactive))
    if interactive:
        sys.stderr.write("\r\033[2K")
    print("Lyrics updates")
    print(
        f"Checked {report.identified_tracks} track(s) with {report.requests} API request(s) "
        f"({report.strategy})."
    )
    if report.recognised_tracks:
        print(f"Recognised {report.recognised_tracks} of them by their site filename or title and length.")
    for warning in report.warnings:
        print(f"Warning: {warning}")

    include_word = getattr(args, "word", False)
    offered = [update for update in report.actionable if _matches(update, args.only)]
    # The user's own lyrics are only replaced when --only names the song.
    own = [update for update in offered if update.own_version is not None and not args.only]
    offered = [update for update in offered if update not in own]
    updates = [update for update in offered if include_word or update.kind.preselected]
    word_only = [update for update in offered if update not in updates]
    problems = [
        update
        for update in report.updates
        if update.kind in {LyricsUpdateKind.FAILED, LyricsUpdateKind.NOT_IN_CATALOGUE}
        and _matches(update, args.only)
    ]
    if not updates:
        print("Everything is up to date.")
    else:
        print(f"\n{len(updates)} update{'s' if len(updates) != 1 else ''} available:")
        for number, update in enumerate(updates, start=1):
            label = _KIND_LABEL.get(update.kind, update.kind.value)
            print(f"  {number:>3}. {update.title} — {label} ({update.summary})")
            print(f"       {update.reference}")
            if args.diff:
                for line in update.diff[:200]:
                    print(f"         {line}")
                if len(update.diff) > 200:
                    print(f"         … {len(update.diff) - 200} more line(s)")
    if word_only:
        print(
            f"\n{len(word_only)} song(s) have word-for-word timing on the site; your line-synced .lrc"
            " files are kept. Add --word to write word-for-word lyrics anyway:"
        )
        for update in word_only:
            print(f"  - {update.title}")
    if own:
        print(
            f"\n{len(own)} song(s) have lyrics that look like your own version, because the .lrc was edited"
            " or the song has another length than on the site. They are kept. Use --only TEXT to update one anyway:"
        )
        for update in own:
            print(f"  - {update.title}")
    if problems:
        print(f"\n{len(problems)} track(s) could not be checked:")
        for update in problems:
            print(f"  - {update.title}: {update.error}")
    if report.unidentified_tracks:
        print(
            f"\n{report.unidentified_tracks} track(s) were skipped because they could not be recognised"
            " in the catalogue with certainty (lyrics are never written to a song that might be wrong)."
        )
        if getattr(args, "skipped", False):
            for skipped in report.skipped:
                if _matches_text(f"{skipped.reference}", args.only):
                    print(f"  - {skipped.reference}\n      {skipped.reason}")
        else:
            print("Run `999 lyrics-updates --skipped` to see which ones and why.")

    if not updates:
        return 0
    if not args.apply:
        print("\nNo files changed. Run `999 lyrics-updates --apply` to write these updates"
              " (add --diff to review, --only TEXT to pick songs).")
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("Refusing to apply without confirmation; pass --yes.", file=sys.stderr)
            return 1
        answer = input(f"\nApply {len(updates)} update(s)? Originals are backed up first. [y/N] ")
        if answer.strip().casefold() not in {"y", "yes"}:
            print("Cancelled. No files changed.")
            return 0
    result = apply_lyrics_updates(settings, updates, progress=_progress(interactive))
    if interactive:
        sys.stderr.write("\r\033[2K")
    for item in result.items:
        mark = "✓" if item.updated else "✗"
        print(f"  {mark} {item.path.name}: {item.message}")
    print(f"\nUpdated {result.updated}, not updated {result.failed}.")
    if result.backup_path:
        print(f"Originals backed up in: {_home(result.backup_path)}")
        print("(999 keeps the newest 10 backups; restore one from Library → m → Go back to a backup.)")
    for warning in result.warnings:
        print(f"Warning: {warning}")
    return 0 if not result.failed else 1
