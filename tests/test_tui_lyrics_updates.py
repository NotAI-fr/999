from __future__ import annotations

import asyncio
from pathlib import Path

from textual.app import App
from textual.widgets import Static

from juice_lyrics.services.library_status import LibrarySnapshot
from juice_lyrics.services.lyrics_updates import (
    LyricsApplyItem,
    LyricsApplyResult,
    LyricsUpdate,
    LyricsUpdateKind,
    LyricsUpdateReport,
)
from juice_lyrics.tui.screens.lyrics_updates import LyricsUpdatesDialog


def _update(name: str, kind=LyricsUpdateKind.CHANGED) -> LyricsUpdate:
    return LyricsUpdate(
        path=Path(f"/music/{name}.mp3"),
        reference=f"{name}.mp3",
        title=name,
        song_id="1",
        kind=kind,
        embedded_changed=True,
        lrc_changed=True,
        diff=("-old words", "+new words"),
        lines_added=1,
        lines_removed=1,
    )


def _text(app: App, selector: str) -> str:
    return str(app.screen.query_one(selector, Static).render())


def test_dialog_lists_updates_shows_diff_and_applies_only_selected():
    report = LyricsUpdateReport(
        (_update("Alpha"), _update("Beta"), _update("Gamma", LyricsUpdateKind.CURRENT)),
        identified_tracks=3,
        unidentified_tracks=2,
        requests=3,
        strategy="per-song",
    )
    applied: list[tuple[LyricsUpdate, ...]] = []
    closed: list[bool] = []

    def apply(settings, chosen, progress=None):
        applied.append(chosen)
        return LyricsApplyResult(tuple(LyricsApplyItem(u.path, True, "ok") for u in chosen), Path("/backups/x"))

    class Host(App):
        def on_mount(self) -> None:
            self.push_screen(
                LyricsUpdatesDialog(
                    object(),
                    LibrarySnapshot(Path("/music"), True, ()),
                    check_provider=lambda settings, snapshot, progress: report,
                    apply_provider=apply,
                ),
                closed.append,
            )

    async def scenario():
        app = Host()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.screen._check_worker.wait()
            await pilot.pause()
            assert "2 updates available" in _text(app, "#lyrics-updates-summary")
            listing = _text(app, "#lyrics-updates-list")
            assert "[x] Alpha" in listing and "[x] Beta" in listing and "Gamma" not in listing
            assert "+new words" in _text(app, "#lyrics-updates-detail")

            await pilot.press("space")  # deselect Alpha
            assert "[ ] Alpha" in _text(app, "#lyrics-updates-list")
            await pilot.press("y")
            assert "Apply 1 update(s)?" in _text(app, "#lyrics-updates-summary")
            await pilot.press("y")
            await app.screen._apply_worker.wait()
            await pilot.pause()
            assert [u.title for u in applied[0]] == ["Beta"]
            assert "Updated 1" in _text(app, "#lyrics-updates-summary")
            assert "Beta" not in _text(app, "#lyrics-updates-list")
            await pilot.press("escape")
            await pilot.pause()
            assert closed == [True]

    asyncio.run(scenario())


def test_s_shows_skipped_songs_with_reasons():
    from juice_lyrics.services.lyrics_updates import SkippedTrack

    report = LyricsUpdateReport(
        (), identified_tracks=0, unidentified_tracks=1, requests=1, strategy="full catalogue",
        skipped=(SkippedTrack(Path("/music/Purple Potion.mp3"), "Purple Potion.mp3", "no site song has this file name"),),
    )

    class Host(App):
        def on_mount(self) -> None:
            self.push_screen(LyricsUpdatesDialog(
                object(), LibrarySnapshot(Path("/music"), True, ()),
                check_provider=lambda settings, snapshot, progress: report,
            ))

    async def scenario():
        app = Host()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.screen._check_worker.wait()
            await pilot.pause()
            assert "s Skipped songs" in _text(app, "#lyrics-updates-help")
            await pilot.press("s")
            await pilot.pause()
            detail = _text(app, "#lyrics-updates-detail")
            assert "Purple Potion.mp3" in detail and "no site song has this file name" in detail

    asyncio.run(scenario())


def test_dialog_stays_open_while_lyrics_are_being_written():
    from threading import Event

    release = Event()
    closed: list[bool] = []
    report = LyricsUpdateReport((_update("Alpha"),), 1, 0, 1, "per-song")

    def apply(settings, chosen, progress=None):
        release.wait(5)
        return LyricsApplyResult(tuple(LyricsApplyItem(u.path, True, "ok") for u in chosen), None)

    class Host(App):
        def on_mount(self) -> None:
            self.push_screen(
                LyricsUpdatesDialog(
                    object(),
                    LibrarySnapshot(Path("/music"), True, ()),
                    check_provider=lambda settings, snapshot, progress: report,
                    apply_provider=apply,
                ),
                closed.append,
            )

    async def scenario():
        app = Host()
        async with app.run_test(size=(140, 40)) as pilot:
            await app.screen._check_worker.wait()
            await pilot.pause()
            await pilot.press("y", "y")
            await pilot.pause()
            worker = app.screen._apply_worker
            await pilot.press("escape", "q")
            await pilot.pause()
            assert closed == []
            release.set()
            await worker.wait()
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert closed == [True]

    try:
        asyncio.run(scenario())
    finally:
        release.set()
