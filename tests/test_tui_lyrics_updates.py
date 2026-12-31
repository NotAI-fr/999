"""The New lyrics list in Library."""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event

from test_tui_library import _app, _finish, _keys, _open_library, _panel, _snapshot, _text, _track, _views

from juice_lyrics.services.lyrics_updates import (
    LyricsApplyItem,
    LyricsApplyResult,
    LyricsUpdate,
    LyricsUpdateKind,
    LyricsUpdateReport,
)
from juice_lyrics.tui.screens.new_lyrics import changes, label


def _update(track, kind=LyricsUpdateKind.CHANGED, **values) -> LyricsUpdate:
    return LyricsUpdate(track.path, track.reference, track.title, "1", kind, **{
        "embedded_changed": True, "lrc_changed": True, "diff": ("@@ -1 +1 @@", "-old words", "+new words"),
        "lines_added": 1, "lines_removed": 1, **values,
    })


def _report(*updates) -> LyricsUpdateReport:
    return LyricsUpdateReport(tuple(updates), len(updates), 0, 1, "per-song")


def _written(chosen, *, failed=()) -> LyricsApplyResult:
    return LyricsApplyResult(tuple(
        LyricsApplyItem(update.path, update.title not in failed, "changed since the check") for update in chosen
    ), Path("/backups/x"))


def test_updates_all_after_asking_but_never_word_for_word_on_its_own(tmp_path):
    root = tmp_path / "music"
    alpha, beta, words = (_track(root, f"{name}.mp3") for name in ("Alpha", "Beta", "Words"))
    applied, scans = [], []

    def apply(settings, chosen, progress=None):
        applied.append([update.title for update in chosen])
        progress("Updating lyrics", 1, len(chosen))
        return _written(chosen)

    async def scenario():
        app = _app(
            tmp_path, lambda settings: scans.append(1) or _snapshot(root, alpha, beta, words),
            lyrics_check_provider=lambda settings, snapshot, progress: _report(
                _update(alpha), _update(beta, LyricsUpdateKind.TIMING, diff=(), timing_changes=3),
                _update(words, LyricsUpdateKind.WORD_TIMED, diff=()),
            ),
            lyrics_apply_provider=apply,
        )
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("tab")
            await _finish(screen, pilot)
            assert _views(app) == ["All 3", "New lyrics 3"]
            assert "u Update all 2" in _keys(app)
            assert "Yours old words On the site new words" in _panel(app)
            await pilot.press("down")
            assert "3 lines moved in time" in _panel(app)

            await pilot.press("u", "enter")
            assert not applied and app.screen is screen
            await pilot.press("u", "y")
            await _finish(screen, pilot)
            assert applied == [["Alpha", "Beta"]]
            assert "Updated the lyrics of 2 songs" in _text(app, "#library-status")
            assert [update.title for update in screen.rows] == ["Words"] and len(scans) == 2

            await pilot.press("u")
            assert app.screen is screen and "Tick the songs" in _text(app, "#library-status")
            await pilot.press("space")
            assert "u Update 1" in _keys(app)
            await pilot.press("u", "y")
            await _finish(screen, pilot)
            assert applied[1:] == [["Words"]]

    asyncio.run(scenario())


def test_ticked_songs_one_song_and_a_song_that_fails(tmp_path):
    root = tmp_path / "music"
    tracks = [_track(root, f"{name}.mp3") for name in ("Alpha", "Beta", "Gamma")]
    applied = []

    def apply(settings, chosen, progress=None):
        applied.append([update.title for update in chosen])
        return _written(chosen, failed={"Beta"})

    async def scenario():
        app = _app(
            tmp_path, lambda settings: _snapshot(root, *tracks),
            lyrics_check_provider=lambda settings, snapshot, progress: _report(*map(_update, tracks)),
            lyrics_apply_provider=apply,
        )
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("tab")
            await _finish(screen, pilot)
            await pilot.press("space", "space")
            assert _text(app, "#library-status") == "2 ticked"
            await pilot.press("u", "y")
            await _finish(screen, pilot)
            assert applied == [["Alpha", "Beta"]]
            assert "1 not updated, Beta: changed since the check" in _text(app, "#library-status")
            assert [update.title for update in screen.rows] == ["Beta", "Gamma"]
            await pilot.press("space", "end", "enter", "u", "y")
            await _finish(screen, pilot)
            assert applied[1:] == [["Gamma"]]

    asyncio.run(scenario())


def test_999_stays_open_while_lyrics_are_being_written(tmp_path):
    root = tmp_path / "music"
    track = _track(root, "Alpha.mp3")
    release = Event()

    def apply(settings, chosen, progress=None):
        release.wait(5)
        return _written(chosen)

    async def scenario():
        app = _app(
            tmp_path, lambda settings: _snapshot(root, track),
            lyrics_check_provider=lambda settings, snapshot, progress: _report(_update(track)),
            lyrics_apply_provider=apply,
        )
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("tab")
            await _finish(screen, pilot)
            await pilot.press("u", "y")
            await pilot.pause()
            assert screen.writing
            await pilot.press("4", "q")
            await pilot.pause()
            assert app.is_running
            release.set()
            await _finish(screen, pilot)
            await pilot.press("q")
            assert not app.is_running

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_changes_pair_old_lines_with_new_ones():
    diff = ("@@ -1,3 +1,3 @@", " same", "-a", "-b", "+c", " same", "+d", "@@ -9 +9 @@", "-e")
    assert changes(diff) == [(["a", "b"], ["c"]), ([], ["d"]), (["e"], [])]


def test_labels_are_plain_words(tmp_path):
    track = _track(tmp_path, "Alpha.mp3")
    assert label(_update(track)) == "1 line corrected"
    assert label(_update(track, LyricsUpdateKind.SYNCED)) == "Now synced"
    assert label(_update(track, LyricsUpdateKind.ADDED)) == "Lyrics added"


def test_your_own_version_is_only_updated_when_you_pick_that_song(tmp_path):
    root = tmp_path / "music"
    alpha, cut = _track(root, "Alpha.mp3"), _track(root, "Cut.mp3")
    applied = []

    async def scenario():
        app = _app(
            tmp_path, lambda settings: _snapshot(root, alpha, cut),
            lyrics_check_provider=lambda settings, snapshot, progress: _report(
                _update(alpha), _update(cut, own_version="length")),
            lyrics_apply_provider=lambda settings, chosen, progress=None: applied.append(
                [update.title for update in chosen]) or _written(chosen),
        )
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("tab")
            await _finish(screen, pilot)
            assert "u Update all 1" in _keys(app)
            await pilot.press("down")
            assert "Your version" in _panel(app) and "not as long as the song on the site" in _panel(app)
            await pilot.press("u", "y")
            await _finish(screen, pilot)
            assert applied == [["Alpha"]]
            await pilot.press("enter", "u")
            assert "You would lose those edits" in " ".join(
                str(widget.render()) for widget in app.screen.query("Static"))
            await pilot.press("y")
            await _finish(screen, pilot)
            assert applied == [["Alpha"], ["Cut"]]

    asyncio.run(scenario())
