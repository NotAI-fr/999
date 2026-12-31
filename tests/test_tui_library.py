import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import struct
import sys
from threading import Event, get_ident
from types import SimpleNamespace

from mutagen.flac import FLAC
from mutagen.id3 import ID3, USLT
from mutagen.mp4 import MP4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console
from textual.containers import VerticalScroll
from textual.events import AppFocus
from textual.widgets import Input

from juice_lyrics.config.settings import Settings
from juice_lyrics.services import (
    CatalogueFilterMetadata,
    CataloguePage,
    CatalogueSearchResult,
    LibraryLrcStatus,
    LibraryLyricStatus,
    LibraryMatchStatus,
    LibrarySnapshot,
    LibraryStateStatus,
    LibraryStatus,
    LibraryTrack,
    LyricAvailability,
    ManualIdentityResult,
    QueueSnapshot,
    SongDetails,
)
from juice_lyrics.services.missing_library import CatalogueCoverage, MissingLibraryReport
from juice_lyrics.services.library_sync import (
    LibrarySyncResult,
    LibrarySyncOptions,
    LibrarySyncPlan,
    MatchOutcome,
    SyncLyricType,
    TrackSyncPlan,
    TrackSyncResult,
    SyncEvent,
    SyncEventKind,
)
from juice_lyrics.backup.manager import BackupRecord
from juice_lyrics.services.library_index_sync import LibraryIndexSyncResult
from juice_lyrics.lyrics.engine import LocalLyricLine
from juice_lyrics.lyrics.engine import DESCRIPTION
from juice_lyrics.services.lyrics_search import (
    LyricsIndexEntry, LyricsSearchIndex,
)
from juice_lyrics.services.download_queue import QueueBatchAddResult, QueueBatchAddStatus
from juice_lyrics.services.settings_snapshot import (
    IntegrationSnapshot,
    IntegrationStatus,
    SettingsSnapshot,
)
from juice_lyrics.tui import JuiceLyricsApp
from juice_lyrics.tui.help import guide_text
from juice_lyrics.tui.screens.library import View, ViewTab


def test_help_shows_the_library_keys():
    text = guide_text("library")
    assert "Search titles, albums and the lyrics on your disk" in text
    assert "New lyrics" in text and "Update all songs" in text


def test_one_search_finds_titles_first_and_then_lyrics(tmp_path):
    root = tmp_path / "music"
    lyric = _track(root, "Lucid Dreams.mp3")
    title = _track(root, "My Shadows.mp3")
    other = _track(root, "Other.mp3")
    fingerprint = (1, 2, 3, 4, 5)
    index = LyricsSearchIndex(root, tuple(
        LyricsIndexEntry(track.reference, track.path, track.title, fingerprint, None, (LocalLyricLine(line, 1, "lrc"),))
        for track, line in ((lyric, "I still see your shadows in my room"), (title, "Shadows"), (other, "Nothing"))
    ))
    built = []

    async def scenario():
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root, lyric, other, title),
            lyrics_search_provider=lambda settings, snapshot: built.append(snapshot) or index,
        )
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_library(app, pilot)
            assert not built
            await pilot.press("slash", *"shadow")
            await _finish(screen, pilot)
            assert [track.title for track in screen.rows] == ["My Shadows", "Lucid Dreams"]
            assert len(built) == 1
            assert "I still see your shadows" in _text(app, "#library-tracks")
            assert _text(app, "#library-status") == "2 songs"
            assert screen.selected_track is title
            await pilot.press("down", "down")  # out of the field, then to the second song
            assert screen.selected_track is lyric
            await pilot.press("escape")
            assert len(screen.rows) == 3 and screen.selected_track is lyric

    asyncio.run(scenario())


def test_unknown_songs_are_looked_up_without_asking(tmp_path, monkeypatch):
    root = tmp_path / "music"
    before, after = _track(root, "Song.mp3", matched=False), _track(root, "Song.mp3")
    calls = []

    def sync(settings, *, previous_snapshot=None, stopped):
        calls.append(stopped())
        return LibraryIndexSyncResult(_snapshot(root, after), identified=1)

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, before), library_index_sync_provider=sync)
        monkeypatch.setattr("juice_lyrics.tui.screens.library.needs_recognising", lambda settings, snapshot: True)
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await _finish(screen, pilot)
            assert calls == [False] and _views(app) == ["All 1", "New lyrics"]
            assert "Recognised 1 song." in _text(app, "#library-status")

    asyncio.run(scenario())


def test_sync_library_is_immediate_single_worker_and_navigation_stays_live(tmp_path):
    root = tmp_path / "music"
    track = _track(root, "Song.mp3", matched=False)
    started = Event()
    release = Event()
    calls = []
    ui_thread = get_ident()

    def sync(settings, *, previous_snapshot=None, stopped):
        calls.append((previous_snapshot, get_ident()))
        started.set()
        assert release.wait(timeout=5)
        return LibraryIndexSyncResult(_snapshot(root, track), new=1, identified=1)

    async def scenario():
        app = _app(
            tmp_path, lambda settings: _snapshot(root, track),
            library_index_sync_provider=sync,
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("r", "r")
            assert await asyncio.to_thread(started.wait, 2)
            assert len(calls) == 1 and calls[0][1] != ui_thread
            assert app.screen.id == "screen-library"
            await pilot.press("question_mark")
            assert app.screen is not screen
            await pilot.press("escape", "4", "3")
            assert app.screen.id == "screen-library"
            release.set()
            await _finish(screen, pilot)
            assert "1 new · 1 recognised" in _text(app, "#library-status")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def _track(
    root: Path,
    name: str,
    *,
    matched: bool = True,
    lyric: LibraryLyricStatus = LibraryLyricStatus.SYNCED,
    lrc: LibraryLrcStatus = LibraryLrcStatus.PRESENT,
    state: LibraryStateStatus = LibraryStateStatus.CURRENT,
    warning: str | None = None,
    media_format: str = "MP3",
    synchronized_source: bool = False,
    identity_locked: bool = False,
    identity_source: str | None = None,
    verification_error: str | None = None,
    content_sha256: str | None = None,
    catalogue_id=None,
) -> LibraryTrack:
    path = root / name
    lrc_path = path.with_suffix(".lrc") if lrc is not LibraryLrcStatus.NONE else None
    return LibraryTrack(
        reference=name,
        path=path,
        relative_path=Path(name),
        filename=name,
        title=path.stem,
        duration_seconds=183.4,
        match_status=LibraryMatchStatus.MATCHED if matched else LibraryMatchStatus.UNMATCHED,
        matched_title=f"{path.stem} (catalogue)" if matched else None,
        lyric_status=lyric,
        lrc_status=lrc,
        lrc_path=lrc_path,
        state_status=state,
        warning=warning,
        media_format=media_format,
        synchronized_source=synchronized_source,
        identity_locked=identity_locked,
        identity_source=identity_source,
        verification_error=verification_error,
        content_sha256=content_sha256,
        catalogue_id=catalogue_id,
    )


def _snapshot(root: Path, *tracks: LibraryTrack, exists: bool = True, warnings=()) -> LibrarySnapshot:
    return LibrarySnapshot(root, exists, tracks, tuple(warnings))


def _atom(name: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, name) + payload


def _real_media_set(root: Path) -> tuple[Path, Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    mp3 = root / "Embedded.mp3"
    mp3.write_bytes(b"")
    tags = ID3()
    tags.add(USLT(encoding=3, lang="eng", desc=DESCRIPTION, text="embedded mp3 line"))
    tags.save(mp3)
    mp3.with_suffix(".lrc").write_text("[00:12.00] timed sidecar line\n", encoding="utf-8")

    flac = root / "Embedded.flac"
    sample_rate = 44_100
    packed = (sample_rate << 44) | (1 << 41) | (15 << 36) | sample_rate
    stream_info = struct.pack(">HH", 4096, 4096) + b"\0" * 6 + packed.to_bytes(8, "big") + b"\0" * 16
    flac.write_bytes(b"fLaC" + b"\x80" + len(stream_info).to_bytes(3, "big") + stream_info)
    flac_tags = FLAC(flac)
    flac_tags["TITLE"] = ["Embedded FLAC"]
    flac_tags["LYRICS"] = ["embedded flac line"]
    flac_tags.save()

    m4a = root / "Embedded.m4a"
    movie_header = _atom(b"mvhd", b"\0\0\0\0" + struct.pack(">IIII", 0, 0, 44_100, 44_100))
    m4a.write_bytes(
        _atom(b"ftyp", b"M4A \0\0\0\0M4A mp42")
        + _atom(b"moov", movie_header)
        + _atom(b"mdat", b"synthetic payload")
    )
    m4a_tags = MP4(m4a)
    m4a_tags.add_tags()
    m4a_tags["\xa9nam"] = ["Embedded M4A"]
    m4a_tags["\xa9lyr"] = ["embedded m4a line"]
    m4a_tags.save()
    return mp3, flac, m4a


def _plan(settings: Settings, tracks: tuple[TrackSyncPlan, ...]) -> LibrarySyncPlan:
    options = LibrarySyncOptions.from_settings(
        settings,
        dry_run=True,
        rmpc_enabled=True,
        lyrics_dir=None,
        state_file=Path(settings.music_dir).parent / "state.json",
    )
    return LibrarySyncPlan(options, tracks, {"files": {}})


def _app(tmp_path: Path, snapshot_provider, preview_provider=None, **providers) -> JuiceLyricsApp:
    settings = Settings(music_dir=tmp_path / "music")
    status = LibraryStatus(settings.music_dir, 0, 0, 0, 0, 0, 0, 0, ())
    return JuiceLyricsApp(
        settings,
        library_status_provider=lambda settings: status,
        queue_snapshot_provider=lambda: QueueSnapshot((), 0, 0, 0, 0, 0),
        catalogue_filters_provider=lambda *args, **kwargs: CatalogueFilterMetadata((), ()),
        library_snapshot_provider=snapshot_provider,
        library_preview_provider=preview_provider or (lambda settings, **kwargs: _plan(settings, ())),
        **providers,
    )


def _text(app: JuiceLyricsApp, selector: str) -> str:
    widget = app.query_one(selector)
    content = getattr(widget, "content", None)
    if content is None:
        content = getattr(widget, "renderable", None)
    # Static.render() returns a RichVisual whose repr is truncated, so read the
    # widget's content directly to get the full plain text.
    return str(content) if content is not None else str(widget.render())


async def _open_library(app: JuiceLyricsApp, pilot):
    await pilot.press("3")
    await pilot.pause()
    await _finish(app.screen, pilot)
    return app.screen


async def _finish(screen, pilot):
    """Wait for everything the Library does in the background."""

    while screen.jobs:
        for worker, _done in list(screen.jobs.values()):
            await worker.wait()
        await pilot.pause()
    await pilot.pause()


def _views(app: JuiceLyricsApp) -> list[str]:
    return [str(tab.renderable) for tab in app.screen.query(ViewTab) if tab.display]


def _panel(app: JuiceLyricsApp) -> str:
    console = Console(width=70, file=StringIO())
    console.print(app.screen.query_one("#library-details").renderable)
    return " ".join(console.file.getvalue().split())


def _keys(app: JuiceLyricsApp) -> str:
    return "   ".join(f"{key} {label}" for key, label in app.screen.keys())


def test_manual_match_search_navigation_and_lock_are_state_only(tmp_path):
    root = tmp_path / "music"
    base = _track(root, "Unknown.flac", matched=False, media_format="FLAC")
    selected: list[tuple[object, str]] = []
    searches: list[str] = []
    current = {"locked": False, "song_id": None, "name": None}

    def snapshot(settings):
        return _snapshot(
            root,
            replace(
                base,
                match_status=(
                    LibraryMatchStatus.MATCHED
                    if current["song_id"] is not None
                    else LibraryMatchStatus.UNMATCHED
                ),
                matched_title=current["name"],
                identity_locked=bool(current["locked"]),
                identity_source="manual" if current["locked"] else None,
            ),
        )

    candidates = (
        CatalogueSearchResult(
            1, 10, "Unknown (v1)", "unreleased", "DRFL", "3:20",
            ("Juice WRLD",), (), None, LyricAvailability.NONE, False,
        ),
        CatalogueSearchResult(
            2, 20, "Unknown", "released", "DRFL", "3:00",
            ("Juice WRLD",), (), "Released/Album/Unknown.mp3",
            LyricAvailability.SYNCED, True,
        ),
    )

    def search(settings, query, **kwargs):
        searches.append(query)
        return CataloguePage(candidates, 1, 50, 2, None, None)

    def save(settings, track, *, song_id, api_name):
        selected.append((song_id, api_name))
        current.update(locked=True, song_id=song_id, name=api_name)
        return ManualIdentityResult(track.reference, song_id, api_name, True, True)

    async def scenario():
        app = _app(
            tmp_path,
            snapshot,
            catalogue_search_provider=search,
            manual_identity_provider=save,
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("enter", "c")
            await pilot.pause()
            dialog = app.screen
            worker = dialog._search_worker
            if worker is not None:
                await worker.wait()
                await pilot.pause()
            assert "Unknown.flac" in _text(app, "#manual-match-context")
            assert "Unknown (v1)" in _text(app, "#manual-match-results")
            assert "released" in _text(app, "#manual-match-results")

            await pilot.press("slash")
            query = app.query_one("#manual-match-query", Input)
            query.value = "Refined Unknown"
            await pilot.press("enter")
            await pilot.pause()
            worker = dialog._search_worker
            if worker is not None:
                await worker.wait()
                await pilot.pause()
            assert searches[-1] == "Refined Unknown"

            await pilot.press("down", "enter")
            await pilot.pause()
            await _finish(screen, pilot)
            assert selected == [(20, "Unknown")]
            assert "chosen by you" in str(screen._info_fields(screen.selected_track))
            assert "Saved: this file is Unknown" in _text(app, "#library-status")

            await pilot.press("enter", "c")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen is screen
            assert selected == [(20, "Unknown")]

    asyncio.run(scenario())


def test_manual_match_empty_or_offline_search_leaves_identity_unchanged(tmp_path):
    root = tmp_path / "music"
    track = _track(root, "Unknown.m4a", matched=False, media_format="M4A")
    saves: list[object] = []

    async def run_case(search):
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root, track),
            catalogue_search_provider=search,
            manual_identity_provider=lambda *args, **kwargs: saves.append(kwargs),
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("enter", "c")
            await pilot.pause()
            dialog = app.screen
            worker = dialog._search_worker
            if worker is not None:
                await worker.wait()
                await pilot.pause()
            text = _text(app, "#manual-match-results")
            assert "No songs found" in text or "could not be searched: offline" in text
            await pilot.press("enter", "escape")
            await pilot.pause()
            assert app.screen is screen

    asyncio.run(
        run_case(lambda *args, **kwargs: CataloguePage((), 1, 50, 0, None, None))
    )
    asyncio.run(
        run_case(
            lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline"))
        )
    )
    assert saves == []


def test_missing_library_loads_in_worker_filters_and_adds_to_existing_queue(tmp_path):
    root = tmp_path / "music"
    owned = _track(root, "Owned.mp3", catalogue_id=1)
    unknown = _track(root, "Unknown.flac", matched=False, media_format="FLAC")
    missing = CatalogueSearchResult(
        1, 2, "Missing (Live)", "released", "GBGR", "3:10",
        ("Juice WRLD",), (), "Compilation/Missing (Live).mp3",
        LyricAvailability.SYNCED, True,
    )
    loaded = Event()
    release = Event()
    calls = []

    def report(settings, snapshot):
        calls.append((snapshot, get_ident()))
        loaded.set()
        assert release.wait(timeout=5)
        return MissingLibraryReport(
            (missing,), frozenset({"1"}), 1, 2, 2, 1,
            CatalogueCoverage.COMPLETE,
        )

    planned = SimpleNamespace(plan=object(), message="Ready", ok=True)
    added = QueueBatchAddResult(QueueBatchAddStatus.ADDED, "Added 1 song to the download queue.", added_count=1)
    queue_calls = []

    def plan(settings, selections):
        queue_calls.append(("plan", selections))
        return planned

    def add(plan_value):
        queue_calls.append(("add", plan_value))
        return added

    async def scenario():
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root, owned, unknown),
            missing_library_provider=report,
            queue_plan_provider=plan,
            queue_add_provider=add,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "f")
            assert await asyncio.to_thread(loaded.wait, 2)
            await pilot.pause()
            assert app.screen.__class__.__name__ == "MissingLibraryDialog"
            assert calls[0][1] != get_ident()
            assert "Comparing" in _text(app, "#missing-library-summary")
            release.set()
            await app.screen._load_worker.wait()
            await pilot.pause()
            summary = _text(app, "#missing-library-summary")
            assert "1 songs" not in summary and "1 song" in summary
            assert "1 of your files is not recognised" in summary
            assert "only a part" not in summary
            assert "Missing (Live)" in _text(app, "#missing-library-list")
            await pilot.press("/"); await pilot.pause()
            await pilot.press("l", "i", "v", "e", "enter")
            assert "Missing (Live)" in _text(app, "#missing-library-list")
            await pilot.press("a")
            if app.screen._queue_worker is not None:
                await app.screen._queue_worker.wait()
            await pilot.pause()
            assert queue_calls == [("plan", (missing,)), ("add", planned.plan)]
            assert "Added 1 song" in _text(app, "#missing-library-summary")
            await pilot.press("question_mark")
            assert app.screen.__class__.__name__ == "HelpScreen"
            await pilot.press("escape"); await pilot.pause(); await pilot.press("escape")
            assert app.screen is screen

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_missing_library_partial_and_offline_states_do_not_claim_completeness(tmp_path):
    root = tmp_path / "music"
    reports = iter((
        MissingLibraryReport((), frozenset(), 1, 3, 10, 1, CatalogueCoverage.PARTIAL, error="offline"),
        MissingLibraryReport((), frozenset(), 1, 0, None, 0, CatalogueCoverage.UNAVAILABLE, error="offline"),
    ))

    async def scenario():
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root, _track(root, "Unknown.m4a", matched=False, media_format="M4A")),
            missing_library_provider=lambda settings, snapshot: next(reports),
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "f")
            await app.screen._load_worker.wait(); await pilot.pause()
            assert "only a part of the site could be read" in _text(app, "#missing-library-summary")
            assert "Nothing to show" in _text(app, "#missing-library-list")
            await pilot.press("escape", "m", "f")
            await app.screen._load_worker.wait(); await pilot.pause()
            assert "The site could not be read" in _text(app, "#missing-library-summary")
            await pilot.press("escape")
            assert app.screen is screen

    asyncio.run(scenario())


def test_rows_only_name_what_is_not_fine_and_the_panel_explains_it(tmp_path):
    root = tmp_path / "music"
    fine = _track(root, "A Fine.mp3")
    plain = _track(root, "B Plain.mp3", lyric=LibraryLyricStatus.PLAIN, lrc=LibraryLrcStatus.NONE)
    none = _track(root, "C None.mp3", lyric=LibraryLyricStatus.NONE, lrc=LibraryLrcStatus.NONE)
    unknown = _track(root, "D Unknown.mp3", matched=False)
    no_lrc = _track(root, "E No file.mp3", lrc=LibraryLrcStatus.MISSING)
    broken = _track(root, "F Broken.mp3", state=LibraryStateStatus.INVALID, warning="Could not hash file")

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, fine, plain, none, unknown, no_lrc, broken))
        async with app.run_test(size=(140, 40)) as pilot:
            screen = await _open_library(app, pilot)
            rows = _text(app, "#library-tracks").splitlines()
            assert [row.split("  ")[0].strip() for row in rows] == [
                "A Fine", "B Plain", "C None", "D Unknown", "E No file", "F Broken",
            ]
            for row, words in zip(rows, ("", "Without timing", "No lyrics", "Not recognised", "No .lrc file", "Problem")):
                assert words in row
            assert "3:03" in rows[0] and "Synced" not in rows[0]
            assert _views(app) == [
                "All 6", "New lyrics", "No lyrics 1", "Without timing 1", "Not recognised 1", "Problems 2",
            ]
            panels = []
            for _ in rows:
                panels.append(_panel(app))
                await pilot.press("down")
            assert "Synced" in panels[0] and "Press Enter" not in panels[0]
            assert "Plain, without timing" in panels[1]
            assert "then u" in panels[2]
            assert "then c" in panels[3]
            assert ".lrc file is missing" in panels[4]
            assert "Could not hash file" in panels[5]
            assert screen.selected_track is broken

    asyncio.run(scenario())


def test_loading_empty_missing_and_provider_error_states(tmp_path):
    started = Event()
    release = Event()

    def slow(settings):
        started.set()
        release.wait(timeout=5)
        return _snapshot(Path(settings.music_dir))

    async def loading_scenario():
        app = _app(tmp_path, slow)
        async with app.run_test() as pilot:
            await pilot.press("3")
            await asyncio.to_thread(started.wait, 2)
            assert "Loading your songs" in _text(app, "#library-tracks")
            await pilot.press("4")
            assert app.screen.id == "screen-downloads"
            release.set()

    async def quit_scenario():
        quit_started = Event()
        quit_release = Event()

        def provider(settings):
            quit_started.set()
            quit_release.wait(timeout=5)
            return _snapshot(Path(settings.music_dir))

        app = _app(tmp_path, provider)
        async with app.run_test() as pilot:
            await pilot.press("3")
            await asyncio.to_thread(quit_started.wait, 2)
            await pilot.press("q")
            assert not app.is_running
            quit_release.set()

    async def states_scenario():
        root = tmp_path / "music"
        responses = [
            _snapshot(root),
            _snapshot(root, exists=False, warnings=(f"Music directory does not exist: {root}",)),
        ]
        app = _app(tmp_path, lambda settings: responses.pop(0))
        async with app.run_test() as pilot:
            await _open_library(app, pilot)
            assert "No songs here yet" in _text(app, "#library-tracks")
            app.screen.refresh_snapshot()
            await _finish(app.screen, pilot)
            assert "does not exist" in _text(app, "#library-status")

        broken = _app(tmp_path, lambda settings: (_ for _ in ()).throw(OSError("permission denied")))
        async with broken.run_test() as pilot:
            await _open_library(broken, pilot)
            assert "could not be read: permission denied" in _text(broken, "#library-status")
            assert broken.screen.id == "screen-library"

    try:
        asyncio.run(loading_scenario())
        asyncio.run(quit_scenario())
        asyncio.run(states_scenario())
    finally:
        release.set()


def test_search_and_lists_do_not_read_the_folder_again(tmp_path):
    root = tmp_path / "music"
    tracks = (
        _track(root, "Alpha Synced.mp3"),
        _track(root, "Beta Plain.mp3", lyric=LibraryLyricStatus.PLAIN, lrc=LibraryLrcStatus.NONE),
        _track(root, "Gamma None.mp3", matched=False, lyric=LibraryLyricStatus.NONE, lrc=LibraryLrcStatus.NONE),
    )
    calls = []

    async def scenario():
        app = _app(tmp_path, lambda settings: calls.append(1) or _snapshot(root, *tracks))
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("slash")
            assert app.focused is app.query_one("#library-query", Input)
            await pilot.press("b", "e")
            assert screen.rows == (tracks[1],)
            await pilot.press("enter", "escape")
            assert screen.rows == tracks
            for view, expected in (
                (View.NO_LYRICS, tracks[2:]), (View.PLAIN, tracks[1:2]), (View.UNKNOWN, tracks[2:]),
                (View.PROBLEM, ()), (View.ALL, tracks),
            ):
                screen.show_view(view)
                assert screen.rows == expected
            await pilot.press("shift+tab")
            assert screen.view is View.UNKNOWN
            await pilot.press("tab")
            assert screen.view is View.ALL
            assert len(calls) == 1

    asyncio.run(scenario())


def test_many_tracks_scroll_in_a_small_window(tmp_path):
    root = tmp_path / "music"
    tracks = tuple(_track(root, f"Track {index:02}.mp3") for index in range(1, 31))

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, *tracks))
        async with app.run_test(size=(80, 24)) as pilot:
            screen = await _open_library(app, pilot)
            scroll = app.query_one("#library-tracks-scroll", VerticalScroll)
            assert screen.has_class("-library-narrow")
            assert scroll.size.height >= 5
            assert len(screen.rows) == 30 and scroll.max_scroll_y > 0
            await pilot.press("end")
            await pilot.pause()
            assert screen.selected_track.reference == "Track 30.mp3"
            assert scroll.scroll_y > 0
            await pilot.press("home", "pagedown")
            assert 0 < screen.selected_index < 29
            await pilot.press("pageup")
            assert screen.selected_index == 0
            assert not app.query_one("#library-details-scroll").display

    asyncio.run(scenario())


def test_refresh_keeps_the_selection_and_ignores_an_older_answer(tmp_path):
    root = tmp_path / "music"
    first, keep, replacement = (_track(root, f"{name}.mp3") for name in ("First", "Keep", "Replacement"))
    stale_started, release_stale = Event(), Event()
    calls = 0

    def provider(settings):
        nonlocal calls
        calls += 1
        if calls == 2:
            stale_started.set()
            release_stale.wait(timeout=5)
            return _snapshot(root, first)
        return {1: _snapshot(root, first, keep), 3: _snapshot(root, keep, replacement)}.get(calls, _snapshot(root, replacement))

    async def scenario():
        app = _app(tmp_path, provider)
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("down")
            screen.refresh_snapshot()
            await asyncio.to_thread(stale_started.wait, 2)
            screen.refresh_snapshot()
            await _finish(screen, pilot)
            assert screen.selected_track is keep
            release_stale.set()
            await pilot.pause(0.05)
            assert "First" not in _text(app, "#library-tracks")
            screen.refresh_snapshot()
            await _finish(screen, pilot)
            assert screen.selected_track is replacement

    try:
        asyncio.run(scenario())
    finally:
        release_stale.set()


def test_a_finished_download_shows_up_while_library_is_open(tmp_path):
    root = tmp_path / "music"
    snapshots = [_snapshot(root, _track(root, "Old.mp3")), _snapshot(root, _track(root, "Old.mp3"), _track(root, "New.mp3"))]

    async def scenario():
        app = _app(tmp_path, lambda settings: snapshots.pop(0))
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            app.invalidate_library_views()
            await _finish(screen, pilot)
            assert "New" in _text(app, "#library-tracks")

    asyncio.run(scenario())


def test_a_song_deleted_in_another_window_leaves_library(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    for name in ("Old.mp3", "Gone.mp3"):
        (root / name).write_bytes(b"audio")

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, *(_track(root, path.name) for path in sorted(root.iterdir()))))
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            assert "Gone" in _text(app, "#library-tracks")
            for _ in range(100):
                if app._music_files is not None:
                    break
                await pilot.pause(0.02)
            (root / "Gone.mp3").unlink()
            app.post_message(AppFocus())
            for _ in range(100):
                await pilot.pause(0.02)
                if "Gone" not in _text(app, "#library-tracks") and "Old" in _text(app, "#library-tracks"):
                    break
            assert "Old" in _text(app, "#library-tracks") and "Gone" not in _text(app, "#library-tracks")

    asyncio.run(scenario())


def test_looking_for_lyrics_waits_for_the_user_to_come_back_before_asking(tmp_path):
    root = tmp_path / "music"
    current, synced, plain, unknown = (_track(root, f"{name}.mp3") for name in ("Current", "Synced", "Plain", "Unknown"))
    started, release = Event(), Event()

    def preview(settings, **kwargs):
        started.set()
        release.wait(timeout=5)
        return _plan(settings, (
            TrackSyncPlan(current.path, MatchOutcome.UNCHANGED, SyncLyricType.NONE),
            TrackSyncPlan(synced.path, MatchOutcome.MATCHED, SyncLyricType.SYNCED, {"name": "Synced API"}),
            TrackSyncPlan(plain.path, MatchOutcome.MATCHED, SyncLyricType.PLAIN, {"name": "Plain API"}),
            TrackSyncPlan(unknown.path, MatchOutcome.UNRESOLVED, SyncLyricType.NONE),
        ))

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, current, synced, plain, unknown), preview)
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "u")
            await asyncio.to_thread(started.wait, 2)
            assert "Looking for lyrics" in _text(app, "#library-status")
            await pilot.press("4")
            release.set()
            await _finish(screen, pilot)
            assert app.screen.id == "screen-downloads"
            await pilot.press("3")
            await pilot.pause()
            assert app.screen.__class__.__name__ == "MaintenanceDialog"
            body = _text(app, "#dialog-body")
            assert "lyrics for 2 songs: 1 with timing, 1 without timing" in body
            assert "Skipped: 1 not recognised" in body and "backed up first" in body

        def broken_preview(settings, **kwargs):
            raise RuntimeError("API unavailable")

        broken = _app(tmp_path, lambda settings: _snapshot(root, current), broken_preview)
        async with broken.run_test() as pilot:
            screen = await _open_library(broken, pilot)
            await pilot.press("m", "u")
            await _finish(screen, pilot)
            assert "API unavailable" in _text(broken, "#library-status")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_library_screen_never_calls_mutating_systems(tmp_path, monkeypatch):
    import juice_lyrics.backup.manager as backup
    import juice_lyrics.lyrics.engine as lyrics
    import juice_lyrics.rmpc.integration as rmpc
    import juice_lyrics.services.library_sync as sync_service
    import juice_lyrics.state as state

    def mutation(*args, **kwargs):
        raise AssertionError("mutation attempted")

    monkeypatch.setattr(sync_service, "execute_library_sync", mutation)
    monkeypatch.setattr(lyrics, "embed_lyrics", mutation)
    monkeypatch.setattr(backup, "backup_file", mutation)
    monkeypatch.setattr(state, "save_state", mutation)
    monkeypatch.setattr(rmpc, "notify_rmpc_index", mutation)
    root = tmp_path / "music"
    track = _track(root, "Read Only.mp3")

    async def scenario():
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root, track),
            lambda settings, **kwargs: _plan(settings, (TrackSyncPlan(track.path, MatchOutcome.UNCHANGED, SyncLyricType.NONE),)),
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("slash", "enter", "down", "up", "y", "escape", "enter", "i", "escape", "m", "u")
            await _finish(screen, pilot)
            assert "Every song has its lyrics" in _text(app, "#library-status")
            screen.refresh_snapshot(verify=True)
            await _finish(screen, pilot)

    asyncio.run(scenario())
    assert not list(tmp_path.rglob("*.mp3"))
    assert not list(tmp_path.rglob("*.lrc"))
    assert not list(tmp_path.rglob("*.json"))


def test_a_flac_with_an_lrc_file_counts_as_synced_and_is_protected(tmp_path):
    root = tmp_path / "music"
    track = _track(root, "Bandit.flac", matched=False, lyric=LibraryLyricStatus.PLAIN, media_format="FLAC")
    calls = []

    def preview(settings, **kwargs):
        calls.append(kwargs)
        return _plan(settings, (TrackSyncPlan(track.path, MatchOutcome.UNCHANGED, SyncLyricType.NONE),))

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, track), preview)
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_library(app, pilot)
            assert "Lyrics Synced" in _panel(app) and "then c" in _panel(app)
            assert _views(app) == ["All 1", "New lyrics", "Not recognised 1"]
            await pilot.press("m", "u")
            await _finish(screen, pilot)
            assert calls == [{"protected_paths": (track.path,)}]
            assert "Every song has its lyrics" in _text(app, "#library-status")

    asyncio.run(scenario())


def test_maintenance_preview_is_cancel_first_then_uses_shared_executor_with_progress(tmp_path):
    root = tmp_path / "music"
    track = _track(root, "Bandit.mp3", lyric=LibraryLyricStatus.NONE, lrc=LibraryLrcStatus.NONE)
    plan = _plan(
        Settings(music_dir=root),
        (TrackSyncPlan(track.path, MatchOutcome.MATCHED, SyncLyricType.SYNCED, {"name": "Bandit"}),),
    )
    executions = []

    def execute(received, *, progress):
        executions.append(received)
        progress(SyncEvent(SyncEventKind.TRACK_COMPLETED, path=track.path))
        return LibrarySyncResult(
            received,
            (TrackSyncResult(track.path, MatchOutcome.MATCHED, SyncLyricType.SYNCED, updated=True),),
            1, 0, 0, 1, 1, tmp_path / "backup",
        )

    async def scenario():
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root, track),
            lambda settings, **kwargs: plan,
            library_execution_provider=execute,
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("enter", "u")
            await _finish(screen, pilot)
            assert app.screen.__class__.__name__ == "MaintenanceDialog"
            assert "backed up first" in _text(app, "#dialog-body")
            await pilot.press("enter")
            assert not executions

            await pilot.press("enter", "u")
            await _finish(screen, pilot)
            await pilot.press("y")
            await _finish(screen, pilot)
            assert executions == [plan]
            assert "Updated the lyrics of 1 song" in _text(app, "#library-status")

    asyncio.run(scenario())


def test_song_menu_lyrics_and_song_info(tmp_path):
    root, *_ = tmp_path / "music", _real_media_set(tmp_path / "music")
    track = _track(root, "Embedded.mp3", catalogue_id=7)
    details = SongDetails(
        1, 7, "Embedded", "unreleased", "GBGR", "3:03", ("Juice WRLD",), ("Nick Mira",), "x.mp3",
        LyricAvailability.SYNCED, None, None, True, alternate_titles=("Other Name",),
    )

    async def scenario():
        app = _app(
            tmp_path, lambda settings: _snapshot(root, track),
            catalogue_details_provider=lambda settings, song_id, **kwargs: details,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("enter")
            menu = _text(app, "#menu-options")
            for option in ("Lyrics", "Song info", "Get the lyrics from the site", "Choose which song this is"):
                assert option in menu
            await pilot.press("y")
            await _finish(screen, pilot)
            # The .lrc file wins, and its lyrics are not shown twice.
            assert _text(app, "#lyrics-window-text") == "timed sidecar line"
            await pilot.press("escape", "enter", "i")
            await _finish(screen, pilot)
            info = dict(field for field in app.screen._fields if field[1])
            assert info["Also called"] == "Other Name" and info["Producers"] == "Nick Mira"
            assert info["Your file"] == str(track.path) and info["Site ID"] == "7"
            await pilot.press("escape")
            assert "Nick Mira" in _panel(app)

    asyncio.run(scenario())


def test_selected_lyric_refresh_scopes_preview_and_cancel_changes_nothing(tmp_path):
    root = tmp_path / "music"
    track = _track(root, "Selected.flac", lyric=LibraryLyricStatus.PLAIN, media_format="FLAC")
    calls = []

    def preview(settings, **kwargs):
        calls.append(kwargs)
        return _plan(settings, (TrackSyncPlan(track.path, MatchOutcome.MATCHED, SyncLyricType.PLAIN),))

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, track), preview)
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("enter", "u")
            await _finish(screen, pilot)
            assert calls == [{"refresh": True, "selected_paths": (track.path,)}]
            assert app.screen.__class__.__name__ == "MaintenanceDialog"
            await pilot.press("escape")
            assert app.screen is screen and not screen.jobs

    asyncio.run(scenario())


def test_checking_every_file_is_read_only_and_shows_the_problems(tmp_path):
    root = tmp_path / "music"
    healthy = _track(root, "Healthy.mp3", synchronized_source=True)
    problem = _track(root, "Problem.m4a", lrc=LibraryLrcStatus.INVALID, media_format="M4A")
    calls = 0

    def snapshot(settings):
        nonlocal calls
        calls += 1
        return _snapshot(root, healthy, problem)

    async def scenario():
        app = _app(tmp_path, snapshot)
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "v")
            await _finish(screen, pilot)
            assert calls == 2
            assert "Checked every file. 1 song with a problem." in _text(app, "#library-status")
            assert screen.rows == (problem,)
            assert not list(tmp_path.rglob("*.lrc"))

    asyncio.run(scenario())


def test_backup_browser_orders_valid_records_and_restore_is_cancel_first(tmp_path):
    root = tmp_path / "music"
    old = tmp_path / "backups" / "old"; new = tmp_path / "backups" / "new"
    old.mkdir(parents=True); new.mkdir(parents=True)
    (old / "old.mp3").write_bytes(b"old"); (new / "new.flac").write_bytes(b"new")
    records = (
        BackupRecord(old, datetime(2026, 1, 1, tzinfo=timezone.utc)),
        BackupRecord(new, datetime(2026, 2, 1, tzinfo=timezone.utc)),
    )
    restores = []

    def restore(backup, music):
        restores.append((backup, music)); return 1

    async def scenario():
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root),
            backup_provider=lambda: records,
            restore_provider=restore,
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "o"); await pilot.pause(0.1)
            body = _text(app, "#backup-list")
            assert body.index("2026-02-01") < body.index("2026-01-01")
            await pilot.press("enter"); await pilot.pause()
            assert app.screen.__class__.__name__ == "RestoreDialog"
            await pilot.press("enter"); await pilot.pause(0.2)
            assert not restores
            assert not screen.jobs
            await pilot.press("m", "o"); await pilot.pause(0.1)
            assert app.screen.__class__.__name__ == "BackupBrowser"
            await pilot.press("enter"); await pilot.pause()
            assert app.screen.__class__.__name__ == "RestoreDialog"
            await pilot.press("y")
            await pilot.pause(0.1)
            assert app.screen.__class__.__name__ == "LibraryScreen"
            assert restores == [(new, root)]

    asyncio.run(scenario())


def test_rmpc_check_is_read_only_and_setup_requires_explicit_confirmation(tmp_path):
    root = tmp_path / "music"
    config = tmp_path / "rmpc.ron"
    integration = IntegrationSnapshot(
        IntegrationStatus.DETECTED_NOT_CONFIGURED,
        Path("/usr/bin/rmpc"),
        config,
        True,
        False,
        "rmpc is detected, but sidecar lyrics are not configured.",
    )
    settings_snapshot = SettingsSnapshot(config, False, (), (), integration, "1.4.0", ())
    setups = []

    def setup(path, music):
        setups.append((path, music)); return path.with_suffix(".bak")

    async def scenario():
        app = _app(
            tmp_path,
            lambda settings: _snapshot(root),
            settings_snapshot_provider=lambda settings: settings_snapshot,
            rmpc_setup_provider=setup,
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "e"); await pilot.pause(0.1)
            assert "may update its configuration" in _text(app, "#dialog-body")
            await pilot.press("enter"); await pilot.pause(0.2)
            assert not setups
            assert not screen.jobs
            await pilot.press("m", "e"); await pilot.pause(0.1)
            assert app.screen.__class__.__name__ == "RmpcDialog"
            await pilot.press("y")
            await pilot.pause(0.1)
            assert app.screen.__class__.__name__ == "LibraryScreen"
            assert setups == [(config, root)]

    asyncio.run(scenario())


def test_old_full_copies_show_their_size_and_go_only_after_asking(tmp_path):
    root = tmp_path / "music"
    records = []
    for name, file in (("one", "a.mp3"), ("two", "b.mp3"), ("small", "c.mp3.lyrics.json")):
        folder = tmp_path / "backups" / name
        folder.mkdir(parents=True)
        (folder / file).write_bytes(b"x" * 2048)
        (folder / "manifest.json").write_text('{"created": "2026-01-01T00:00:00+00:00", "files": [{"file": "a"}]}')
        records.append(BackupRecord(folder, datetime(2026, 1, 1, tzinfo=timezone.utc)))

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root), backup_provider=lambda: tuple(records))
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "o")
            await pilot.pause(0.1)
            text = _text(app, "#backup-list")
            assert "Full copy, 2.1 KB" in text and "1 song Lyrics" in " ".join(text.split())
            await pilot.press("x", "f")
            await pilot.pause()
            assert app.screen.__class__.__name__ == "DeleteBackupsDialog"
            await pilot.press("enter")
            await pilot.pause()
            assert all(record.path.exists() for record in records)
            await pilot.press("m", "o")
            await pilot.pause(0.1)
            await pilot.press("x", "f", "y")
            await _finish(screen, pilot)
            assert [record.path.exists() for record in records] == [False, False, True]
            assert "2 backups deleted, 4.1 KB freed" in _text(app, "#library-status")

    asyncio.run(scenario())


def test_restore_failure_is_reported_safely_without_refreshing_library(tmp_path):
    root = tmp_path / "music"
    backup = tmp_path / "backups" / "run"
    backup.mkdir(parents=True)
    (backup / "song.m4a").write_bytes(b"backup")
    record = BackupRecord(backup, datetime(2026, 3, 1, tzinfo=timezone.utc))
    scans = 0

    def snapshot(settings):
        nonlocal scans
        scans += 1
        return _snapshot(root)

    def fail_restore(*args):
        raise OSError("destination is read-only")

    async def scenario():
        app = _app(
            tmp_path,
            snapshot,
            backup_provider=lambda: (record,),
            restore_provider=fail_restore,
        )
        async with app.run_test() as pilot:
            screen = await _open_library(app, pilot)
            await pilot.press("m", "o"); await pilot.pause(0.1)
            await pilot.press("enter"); await pilot.pause()
            await pilot.press("y"); await pilot.pause(0.1)
            assert "could not be put back: destination is read-only" in _text(app, "#library-status")
            assert scans == 1
            assert screen.snapshot is not None

    asyncio.run(scenario())


def test_new_lyrics_leaves_songs_alone_that_the_site_cannot_recognise(tmp_path, monkeypatch):
    root = tmp_path / "music"
    from juice_lyrics.api import client as api_client

    pages = []

    def fake_cached_get(settings, url, cache_name, refresh):
        pages.append(url)
        return {"count": 1, "next": None, "results": [
            {"id": 7, "name": "Something Else", "path": "Compilation/Something Else.mp3", "length": "3:00"},
        ]}

    monkeypatch.setattr(api_client, "_cached_get", fake_cached_get)

    async def scenario():
        app = _app(tmp_path, lambda settings: _snapshot(root, _track(root, "Unknown.mp3", matched=False)))
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_library(app, pilot)
            assert not pages
            await pilot.press("tab")
            await _finish(screen, pilot)
            assert "same as on the site" in _text(app, "#library-tracks")
            assert "1 song could not be compared" in _text(app, "#library-status")
            assert len([url for url in pages if "/songs/" in url]) == 1
            await pilot.press("m", "c")
            await pilot.pause()
            assert "Unknown.mp3" in _text(app, "#lyrics-window-text")

    asyncio.run(scenario())
