import asyncio
import re
from dataclasses import replace
from pathlib import Path
import sys
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest
from rich.console import Console, Group
from rich.table import Table
from textual.containers import VerticalScroll
from textual.events import AppFocus
from textual.widgets import Input, Select, Static

from juice_lyrics.config.settings import Settings
from juice_lyrics.services import LibraryStatus, QueueSnapshot
from juice_lyrics.services.catalogue import (
    CatalogueSearchResult,
    CatalogueFilterMetadata,
    CatalogueFilterOption,
    CataloguePage,
    LyricAvailability,
    SongDetails,
)
from juice_lyrics.services.download_queue import (
    DownloadAllPlan,
    DownloadAllResult,
    DownloadBatchStatus,
    DownloadExecutionAction,
    DownloadExecutionPlan,
    DownloadQueueItem,
    DownloadQueueItemStatus,
    DownloadQueueSnapshot,
    PlannedQueueItem,
    QueueAddPlan,
    QueueAddResult,
    QueueAddStatus,
    QueueBatchAddItem,
    QueueBatchAddItemStatus,
    QueueBatchAddPlan,
    QueueBatchAddResult,
    QueueBatchAddStatus,
)
from juice_lyrics.acquisition.models import AcquisitionItem
from juice_lyrics.tui import JuiceLyricsApp
from juice_lyrics.tui.help import guide_text
from juice_lyrics.tui.icons import NERD, PLAIN
from juice_lyrics.tui.row_list import RowList


def _result(
    index: int,
    title: str,
    *,
    lyrics: LyricAvailability = LyricAvailability.SYNCED,
    downloadable: bool = True,
) -> CatalogueSearchResult:
    return CatalogueSearchResult(
        selection_index=index,
        song_id=index,
        title=title,
        category="unreleased",
        era="DRFL",
        length="3:21",
        artists=("Juice WRLD",),
        producers=(f"Producer {index}",),
        media_path=f"Tracks/{title}.mp3" if downloadable else None,
        lyrics=lyrics,
        downloadable=downloadable,
    )


def _details(
    result: CatalogueSearchResult,
    *,
    synced: str | None = None,
    plain: str | None = None,
) -> SongDetails:
    return SongDetails(
        selection_index=result.selection_index,
        song_id=result.song_id,
        title=result.title,
        category=result.category,
        era=result.era,
        length=result.length,
        artists=result.artists,
        producers=result.producers,
        media_path=result.media_path,
        lyrics=result.lyrics,
        synced_lyrics=synced,
        plain_lyrics=plain,
        downloadable=result.downloadable,
    )


def _app(
    tmp_path: Path,
    *,
    search,
    details=None,
    filters=None,
    queue_plan=None,
    queue_add=None,
    downloads=None,
    session_media=None,
    session_plan=None,
) -> JuiceLyricsApp:
    return JuiceLyricsApp(
        Settings(music_dir=tmp_path / "music"),
        library_status_provider=lambda settings: LibraryStatus(
            tmp_path / "music", 0, 0, 0, 0, 0, 0, 0
        ),
        queue_snapshot_provider=lambda: QueueSnapshot((), 0, 0, 0, 0, 0),
        catalogue_search_provider=search,
        catalogue_details_provider=details or (lambda *args, **kwargs: None),
        catalogue_filters_provider=filters or (lambda *args, **kwargs: CatalogueFilterMetadata(
            categories=(
                CatalogueFilterOption("Released", "released"),
                CatalogueFilterOption("Unreleased", "unreleased"),
            ),
            eras=(
                CatalogueFilterOption("DRFL", "DRFL", 110),
                CatalogueFilterOption("JW3", "JW3", 111),
            ),
        )),
        queue_plan_provider=queue_plan or (lambda *args, **kwargs: QueueAddResult(
            QueueAddStatus.INVALID_SELECTION, "Queue planning is not configured for this test."
        )),
        queue_add_provider=queue_add or (lambda plan: QueueAddResult(
            QueueAddStatus.SAVE_FAILED, "Queue writing is not configured for this test."
        )),
        downloads_queue_provider=downloads or (lambda: DownloadQueueSnapshot((), 0, 0, 0, 0, 0)),
        session_media_provider=session_media,
        session_plan_provider=session_plan,
    )


def _lyrics_window(app: JuiceLyricsApp) -> str:
    found = app.screen.query("#lyrics-window-text")
    return str(found.first(Static).renderable) if found else ""


def _text(app: JuiceLyricsApp, selector: str) -> str:
    widget = app.query_one(selector)
    content = getattr(widget, "content", None)
    if content is None:
        content = getattr(widget, "renderable", None)
    if isinstance(content, (Group, Table)):
        console = Console(width=200, color_system=None)
        with console.capture() as shown:
            console.print(content)
        return "\n".join(line.rstrip() for line in shown.get().splitlines())
    # Static.render() returns a RichVisual whose repr is truncated, so read the
    # widget's content directly to get the full plain text.
    return str(content) if content is not None else str(widget.render())


def _queue_plan(tmp_path: Path, result: CatalogueSearchResult) -> QueueAddPlan:
    item = AcquisitionItem(
        identifier=str(result.song_id),
        title=result.title or "Unknown",
        url="https://example.invalid/song.mp3",
        destination=tmp_path / "music" / f"{result.title}.mp3",
        metadata={"artist": "Juice WRLD", "category": result.category or "", "era": result.era or ""},
    )
    return QueueAddPlan((PlannedQueueItem(
        item=item,
        song_id=str(result.song_id),
        artist="Juice WRLD",
        category=result.category,
        era=result.era,
    ),))


def _batch_plan(
    tmp_path: Path,
    results: tuple[CatalogueSearchResult, ...],
    *,
    extra: tuple[QueueBatchAddItem, ...] = (),
) -> QueueBatchAddPlan:
    items = []
    for result in results:
        single = _queue_plan(tmp_path, result).items[0]
        items.append(QueueBatchAddItem(
            str(result.song_id),
            result.title or "Unknown",
            QueueBatchAddItemStatus.ELIGIBLE,
            "Ready to add.",
            single,
        ))
    return QueueBatchAddPlan(tuple(items) + extra)


def _chosen(app: JuiceLyricsApp) -> str | None:
    """The title of the highlighted song."""

    row = app.query_one("#browse-results", RowList).selected
    assert row == app.screen.selected_index
    return app.screen.results[row].title


async def _until(pilot, ready) -> None:
    for _ in range(200):
        if ready():
            return
        await pilot.pause(0.02)
    raise AssertionError("nothing happened")


async def _open_browse(app: JuiceLyricsApp, pilot):
    await pilot.press("2")
    await pilot.pause()
    return app.screen


async def _wait_queue_add(browse, pilot):
    worker = browse._queue_add_worker
    if worker is not None:
        await worker.wait()
    await pilot.pause(0.2)


async def _submit(app: JuiceLyricsApp, pilot, query: str):
    field = app.query_one("#browse-query", Input)
    field.value = query
    field.focus()
    await pilot.press("enter")
    await pilot.pause()
    worker = app.screen._search_worker
    if worker is not None:
        await worker.wait()
        await pilot.pause()


def test_browse_is_functional_slash_focuses_and_empty_query_does_not_search(tmp_path):
    calls = []

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: calls.append((args, kwargs)) or ())
        async with app.run_test() as pilot:
            screen = await _open_browse(app, pilot)
            assert screen.__class__.__name__ == "BrowseScreen"
            assert app.query_one("#browse-results") is not None
            await pilot.press("/")
            assert app.focused is app.query_one("#browse-query")
            await pilot.press("enter")
            await pilot.pause()
            assert calls == []
            assert "Search for a song, or choose a category or era" in _text(app, "#browse-status")

    asyncio.run(scenario())


def test_filter_only_searches_forward_category_era_and_both_from_filter_fields(tmp_path):
    calls = []

    def search(settings, query, **kwargs):
        if kwargs["category"] == "recording_session":
            return ()
        calls.append((query, kwargs))
        return (_result(1, "Filtered Song"),)

    async def submit_from(app, pilot, selector):
        field = app.query_one(selector, Select)
        field.focus()
        await pilot.pause()
        worker = app.screen._search_worker
        assert worker is not None
        await worker.wait()
        await pilot.pause()

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)

            app.query_one("#browse-category", Select).value = "unreleased"
            await submit_from(app, pilot, "#browse-category")
            assert calls[-1] == ("", {"category": "unreleased", "era": None, "page": 1, "page_size": 50, "refresh": False})

            app.query_one("#browse-category", Select).value = ""
            app.query_one("#browse-era", Select).value = "DRFL"
            await submit_from(app, pilot, "#browse-era")
            assert calls[-1] == ("", {"category": None, "era": "DRFL", "page": 1, "page_size": 50, "refresh": False})

            app.query_one("#browse-category", Select).value = "unreleased"
            await submit_from(app, pilot, "#browse-category")
            assert calls[-1] == ("", {"category": "unreleased", "era": "DRFL", "page": 1, "page_size": 50, "refresh": False})
            assert "Filtered Song" in _text(app, "#browse-results")

    asyncio.run(scenario())


def test_filter_boxes_show_all_once_the_options_have_loaded(tmp_path):
    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: ())
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            for selector in ("#browse-category", "#browse-era"):
                field = app.query_one(selector, Select)
                assert not field.disabled
                assert "'All " in str(field.query_one("#label", Static).render())

    asyncio.run(scenario())


def test_filter_only_loading_empty_and_error_states(tmp_path):
    started = Event()
    release = Event()
    mode = "slow"

    def search(settings, query, **kwargs):
        if mode == "slow":
            started.set()
            release.wait(timeout=5)
            return (_result(1, "Era Song"),)
        if mode == "empty":
            return ()
        raise RuntimeError("filtered catalogue failed")

    async def submit_era(app, pilot):
        field = app.query_one("#browse-era", Select)
        field.value = "DRFL"
        field.focus()
        app.screen.submit_search(refresh=False)
        await pilot.pause()

    async def scenario():
        nonlocal mode
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await submit_era(app, pilot)
            await asyncio.to_thread(started.wait, 2)
            assert "Searching" in _text(app, "#browse-status")
            release.set()
            await app.screen._search_worker.wait()
            await pilot.pause()
            assert "Era Song" in _text(app, "#browse-results")

            mode = "empty"
            await submit_era(app, pilot)
            await app.screen._search_worker.wait()
            await pilot.pause()
            assert "No songs found" in _text(app, "#browse-status")

            mode = "error"
            await submit_era(app, pilot)
            await app.screen._search_worker.wait()
            await pilot.pause()
            assert "filtered catalogue failed" in _text(app, "#browse-status")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_filter_only_refresh_and_screen_switch_preserve_blank_title_and_state(tmp_path):
    calls = []
    results = (_result(1, "One"), _result(2, "Two"))

    def search(settings, query, **kwargs):
        if kwargs["category"] == "recording_session":
            return ()
        calls.append((query, kwargs))
        return results

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            app.query_one("#browse-category", Select).value = "unreleased"
            app.query_one("#browse-era", Select).value = "DRFL"
            await pilot.pause()
            await app.screen._search_worker.wait()
            await pilot.pause()
            await pilot.press("down", "3", "2")
            await pilot.pause()
            assert app.query_one("#browse-query", Input).value == ""
            assert app.query_one("#browse-category", Select).value == "unreleased"
            assert app.query_one("#browse-era", Select).value == "DRFL"
            assert _chosen(app) == "Two"

            await pilot.press("r")
            await app.screen._search_worker.wait()
            await pilot.pause()
            assert calls[-1] == ("", {"category": "unreleased", "era": "DRFL", "page": 1, "page_size": 50, "refresh": True})

    asyncio.run(scenario())


def test_new_filter_only_search_supersedes_stale_filter_results(tmp_path):
    first_started = Event()
    release_first = Event()

    def search(settings, query, **kwargs):
        if kwargs["era"] == "DRFL":
            first_started.set()
            release_first.wait(timeout=5)
            return (_result(1, "Stale Era"),)
        return (_result(1, "Fresh Era"),)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            era = app.query_one("#browse-era", Select)
            era.value = "DRFL"
            era.focus()
            await pilot.pause()
            await asyncio.to_thread(first_started.wait, 2)

            era.value = "JW3"
            era.focus()
            await pilot.pause()
            current = app.screen._search_worker
            assert current is not None
            await current.wait()
            await pilot.pause()
            assert "Fresh Era" in _text(app, "#browse-results")

            release_first.set()
            await pilot.pause()
            assert "Stale Era" not in _text(app, "#browse-results")

    try:
        asyncio.run(scenario())
    finally:
        release_first.set()


def test_search_forwards_filters_and_preserves_service_order(tmp_path):
    calls = []
    expected = (_result(1, "First"), _result(2, "Second"), _result(3, "Third"))

    def search(settings, query, **kwargs):
        if kwargs["category"] == "recording_session":
            return ()
        calls.append((query, kwargs))
        return expected

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test(size=(120, 30)) as pilot:
            await _open_browse(app, pilot)
            app.query_one("#browse-category", Select).value = "unreleased"
            app.query_one("#browse-era", Select).value = "DRFL"
            await _submit(app, pilot, "rental")

            assert calls[-1] == ("rental", {"category": "unreleased", "era": "DRFL", "page": 1, "page_size": 50, "refresh": False})
            rendered = _text(app, "#browse-results")
            assert rendered.index("First") < rendered.index("Second") < rendered.index("Third")

    asyncio.run(scenario())


def test_slow_search_shows_loading_and_navigation_remains_responsive(tmp_path):
    started = Event()
    release = Event()

    def search(*args, **kwargs):
        started.set()
        assert release.wait(timeout=5)
        return (_result(1, "Rental"),)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            field = app.query_one("#browse-query", Input)
            field.value = "rental"
            field.focus()
            await pilot.press("enter")
            await asyncio.to_thread(started.wait, 2)
            assert "Searching" in _text(app, "#browse-status")
            await pilot.press("3")
            await pilot.pause()
            assert app.screen.id == "screen-library"
            await pilot.press("2")
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            release.set()
            worker = app.screen._search_worker
            assert worker is not None
            await worker.wait()
            await pilot.pause()
            assert "Rental" in _text(app, "#browse-results")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_q_exits_during_slow_search(tmp_path):
    started = Event()
    release = Event()

    def search(*args, **kwargs):
        started.set()
        release.wait(timeout=5)
        return ()

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            field = app.query_one("#browse-query", Input)
            field.value = "slow"
            field.focus()
            await pilot.press("enter")
            await asyncio.to_thread(started.wait, 2)
            await pilot.press("q")
            assert not app.is_running
            release.set()

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_empty_results_and_provider_errors_are_safe(tmp_path):
    calls = 0

    def search(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ()
        raise RuntimeError("catalogue is unavailable")

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "missing")
            assert "No songs found" in _text(app, "#browse-status")
            await _submit(app, pilot, "broken")
            assert "catalogue is unavailable" in _text(app, "#browse-status")
            assert app.is_running

    asyncio.run(scenario())


def test_new_search_supersedes_stale_worker_result(tmp_path):
    first_started = Event()
    release_first = Event()

    def search(settings, query, **kwargs):
        if query == "first":
            first_started.set()
            release_first.wait(timeout=5)
            return (_result(1, "Stale Result"),)
        return (_result(1, "Fresh Result"),)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            field = app.query_one("#browse-query", Input)
            field.value = "first"
            field.focus()
            await pilot.press("enter")
            await asyncio.to_thread(first_started.wait, 2)

            field.value = "second"
            field.focus()
            await pilot.press("enter")
            current = app.screen._search_worker
            assert current is not None
            await current.wait()
            await pilot.pause()
            assert "Fresh Result" in _text(app, "#browse-results")

            release_first.set()
            await pilot.pause()
            assert "Stale Result" not in _text(app, "#browse-results")

    try:
        asyncio.run(scenario())
    finally:
        release_first.set()


def test_moving_shows_the_song_at_once_and_lyrics_open_in_a_window(tmp_path):
    results = (_result(1, "One"), _result(2, "Two"), _result(3, "Three"))
    detail_calls = []

    def details(settings, query, **kwargs):
        detail_calls.append((query, kwargs))
        selected = results[kwargs["selection_index"] - 1]
        return _details(selected, synced=f"[00:01.00] lyric {query}\n[00:02.50][00:09.00] again")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: results, details=details)
        async with app.run_test(size=(120, 30)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            assert _chosen(app) == "One"
            await pilot.press("down", "j", "k")
            assert _chosen(app) == "Two"
            assert "Producer 2" in _text(app, "#browse-details")
            await _until(pilot, lambda: len(detail_calls) == 1 or (2, {"selection_index": 2}) in detail_calls)
            await pilot.press("y")
            await _until(pilot, lambda: "lyric 2\nagain" in _lyrics_window(app))
            assert "00:01" not in _lyrics_window(app)
            await pilot.press("escape")
            # The songs that were only passed are not asked for.
            assert (3, {"selection_index": 3}) not in detail_calls
            assert "lyric 2" not in _text(app, "#browse-details")
            calls = len(detail_calls)
            await pilot.press("down", "up", "enter", "y")
            assert "lyric 2" in _lyrics_window(app)
            await pilot.press("y")
            assert app.screen.id == "screen-browse"
            await pilot.pause(0.4)
            assert len(detail_calls) == calls

    asyncio.run(scenario())


def test_details_say_what_lyrics_a_song_has(tmp_path):
    results = (
        _result(1, "Synced", lyrics=LyricAvailability.SYNCED),
        _result(2, "Plain", lyrics=LyricAvailability.PLAIN),
        _result(3, "Missing", lyrics=LyricAvailability.NONE, downloadable=False),
    )

    def details(settings, query, **kwargs):
        result = results[kwargs["selection_index"] - 1]
        if query == 3:
            raise RuntimeError("the site is away")
        return _details(result, synced="[00:01.00] timed line", plain="ordinary plain lyrics")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: results, details=details)
        async with app.run_test(size=(120, 32)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "lyrics")
            assert re.search(r"Lyrics +Synced", _text(app, "#browse-details"))
            await pilot.press("down")
            assert re.search(r"Lyrics +Plain", _text(app, "#browse-details"))
            # Not loaded yet: the window opens at once and fills in.
            await pilot.press("y")
            await _until(pilot, lambda: "ordinary plain lyrics" in _lyrics_window(app))
            await pilot.press("escape", "down")
            assert re.search(r"Lyrics +None", _text(app, "#browse-details"))
            await pilot.press("y")
            assert app.screen.id == "screen-browse"
            assert "no lyrics" in _text(app, "#browse-status")
            assert NERD.no_audio in _text(app, "#browse-results").splitlines()[2]
            assert "No audio on the site" in _text(app, "#browse-details")
            await _until(pilot, lambda: "Could not be checked" in _text(app, "#browse-details"))

    asyncio.run(scenario())


def test_lyrics_that_failed_to_load_are_tried_again(tmp_path):
    song = _result(1, "Away")
    away = [True]

    def details(settings, query, **kwargs):
        if away[0]:
            raise RuntimeError("the site is away")
        return _details(song, synced="[00:01.00] back again")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,), details=details)
        async with app.run_test(size=(120, 32)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "away")
            await pilot.press("y")
            await _until(pilot, lambda: "the site is away" in _lyrics_window(app))
            away[0] = False
            await pilot.press("escape", "y")
            await _until(pilot, lambda: "back again" in _lyrics_window(app))

    asyncio.run(scenario())


def test_the_panel_shows_the_site_data_and_song_info_the_rest(tmp_path):
    song = replace(_result(1, "Facts"), facts=(("Recorded", "March 28, 2018"), ("File names", "facts-v2")))

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,))
        async with app.run_test(size=(120, 32)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "facts")
            assert re.search(r"Recorded +March 28, 2018", _text(app, "#browse-details"))
            assert "facts-v2" not in _text(app, "#browse-details")
            await pilot.press("enter", "i")
            await pilot.pause()
            shown = _text(app, "#song-info-fields")
            assert "March 28, 2018" in shown and "facts-v2" in shown

    asyncio.run(scenario())


def test_refresh_forwards_refresh_and_state_survives_section_switch(tmp_path):
    calls = []
    results = (_result(1, "One"), _result(2, "Two"))

    def search(settings, query, **kwargs):
        calls.append((query, kwargs))
        return results

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "persist")
            await pilot.press("down")
            await pilot.press("3", "2")
            await pilot.pause()
            assert app.query_one("#browse-query", Input).value == "persist"
            assert _chosen(app) == "Two"
            await pilot.press("r")
            worker = app.screen._search_worker
            assert worker is not None
            await worker.wait()
            await pilot.pause()
            assert calls[-1] == ("persist", {"category": None, "era": None, "page": 1, "page_size": 50, "refresh": True})

    asyncio.run(scenario())


def test_narrow_browse_hides_the_details_and_keeps_song_info(tmp_path):
    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (_result(1, "Narrow Song"),))
        async with app.run_test(size=(50, 24)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "narrow")
            assert _chosen(app) == "Narrow Song"
            assert not app.query_one("#browse-details-scroll").region
            assert "Narrow Song" in _text(app, "#browse-results") and "3:21" in _text(app, "#browse-results")
            assert app.query_one("#browse-results-scroll").size.height >= 5
            await pilot.press("enter", "i")
            await pilot.pause()
            assert app.screen.__class__.__name__ == "SongInfoDialog"
            shown = _text(app, "#song-info-fields")
            for value in ("DRFL", "unreleased", "Producer 1", "Synced", "Not in your library"):
                assert value in shown
            await pilot.press("escape")
            assert app.screen.id == "screen-browse"

    asyncio.run(scenario())


def test_browse_is_read_only_and_has_no_live_api_dependency(tmp_path, monkeypatch):
    import juice_lyrics.api.client as api_client

    monkeypatch.setattr(
        api_client,
        "api_get",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live API called")),
    )
    calls = []

    async def scenario():
        app = _app(
            tmp_path,
            search=lambda *args, **kwargs: calls.append("search") or (_result(1, "Offline"),),
            details=lambda *args, **kwargs: calls.append("details") or _details(_result(1, "Offline")),
        )
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "offline")
            await _until(pilot, lambda: "details" in calls)

    asyncio.run(scenario())
    assert calls == ["search", "details"]
    assert not list(tmp_path.rglob("*.mp3"))
    assert not list(tmp_path.rglob("*.flac"))
    assert not list(tmp_path.rglob("*.json"))
    assert not list(tmp_path.rglob("*.lrc"))
    assert not list(tmp_path.rglob("*.toml"))


def test_the_list_continues_by_itself_and_refresh_starts_over(tmp_path):
    calls = []

    def search(settings, query, **kwargs):
        calls.append(kwargs.copy())
        page = kwargs["page"]
        if page == 3 and not kwargs["refresh"] and len(calls) == 3:
            raise RuntimeError("the site is away")
        start = (page - 1) * 50 + 1
        results = tuple(_result(index, f"Song {index}") for index in range(start, min(start + 50, 126)))
        return CataloguePage(results, page, 50, 125, page + 1 if page < 3 else None, page - 1 or None)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test(size=(120, 24)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            browse = app.screen
            assert "125 songs" in _text(app, "#browse-status")
            assert [call["page"] for call in calls] == [1]
            for _ in range(3):
                await pilot.press("pagedown")
            await _until(pilot, lambda: len(browse.results) == 100)
            assert [call["page"] for call in calls] == [1, 2]
            selected = _chosen(app)

            # A page that fails says so, and moving on tries it again.
            await pilot.press("end")
            assert selected != _chosen(app) == "Song 100"
            await _until(pilot, lambda: "the site is away" in _text(app, "#browse-status"))
            await pilot.press("up")
            await _until(pilot, lambda: len(browse.results) == 125)
            assert _chosen(app) == "Song 99"
            await pilot.press("end")
            assert _chosen(app) == "Song 125"
            assert [call["page"] for call in calls] == [1, 2, 3, 3]

            await pilot.press("r")
            await browse._search_worker.wait()
            await pilot.pause()
            assert _chosen(app) == "Song 1" and len(browse.results) == 50
            assert calls[-1]["page"] == 1 and calls[-1]["refresh"] is True

    asyncio.run(scenario())


def test_list_navigation_keeps_the_chosen_song_visible(tmp_path):
    calls = []

    def search(settings, query, **kwargs):
        calls.append(kwargs.copy())
        page = kwargs["page"]
        start = (page - 1) * 50 + 1
        results = tuple(_result(index, f"Song {index}") for index in range(start, start + 50))
        return CataloguePage(results, page, 50, 1485, page + 1, page - 1 if page > 1 else None)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test(size=(80, 24)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            scroll = app.query_one("#browse-results-scroll", VerticalScroll)
            rendered = _text(app, "#browse-results")

            assert len(app.screen.results) == 50
            assert "Song 1" in rendered and "Song 50" in rendered
            assert scroll.max_scroll_y > 0
            for _ in range(34):
                await pilot.press("down")
            await pilot.pause()
            assert app.screen.selected_index == 34
            assert _chosen(app) == "Song 35"
            assert "Song 35" in _text(app, "#browse-details")
            assert scroll.scroll_y <= 34 < scroll.scroll_y + scroll.size.height

            await pilot.press("end")
            await pilot.pause()
            assert app.screen.selected_index >= 49
            assert scroll.scroll_y <= app.screen.selected_index < scroll.scroll_y + scroll.size.height

            await pilot.press("home", "pagedown")
            await pilot.pause()
            page_step_index = app.screen.selected_index
            assert 0 < page_step_index < 49
            await pilot.press("pageup")
            await pilot.pause()
            assert app.screen.selected_index == 0

            await pilot.click("#browse-results", offset=(5, 3))
            assert app.screen.selected_index == 3
            await pilot.click("#browse-results", offset=(5, 3))
            await pilot.pause()
            assert app.screen.__class__.__name__ == "MenuDialog"

    asyncio.run(scenario())


def test_help_shows_the_keys_of_the_current_section(tmp_path):
    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: ())
        async with app.run_test(size=(80, 24)) as pilot:
            await _open_browse(app, pilot)
            await pilot.press("question_mark")
            assert app.screen.__class__.__name__ == "HelpScreen"
            help_text = _text(app, "#help-content")
            assert "Listen before you download" in help_text and "Everywhere" in help_text
            assert "Retry failed song" not in help_text
            await pilot.press("escape", "4", "question_mark")
            help_text = _text(app, "#help-content")
            assert "try it again when it failed" in help_text and "Listen before you download" not in help_text

    asyncio.run(scenario())


def test_help_opens_everywhere_and_traps_navigation(tmp_path):
    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: ())
        async with app.run_test(size=(70, 22)) as pilot:
            for section in ("home", "browse", "library", "downloads", "settings"):
                if app.focused is not None and isinstance(app.focused, Input):
                    await pilot.press("escape")
                await pilot.press(str(("home", "browse", "library", "downloads", "settings").index(section) + 1))
                await pilot.press("question_mark")
                assert app.screen.__class__.__name__ == "HelpScreen"
                guide = _text(app, "#help-content")
                assert "Everywhere" in guide and "Questions" in guide
                await pilot.press("2")
                assert app.screen.__class__.__name__ == "HelpScreen"
                await pilot.press("escape")
                assert app.screen.id == f"screen-{section}"

    asyncio.run(scenario())


def test_search_input_accepts_q_and_help_can_open_while_focused(tmp_path):
    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: ())
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            field = app.query_one("#browse-query", Input)
            field.focus()
            await pilot.press("q", "1", "0")
            assert field.value == "q10"
            assert app.screen.id == "screen-browse"
            await pilot.press("question_mark")
            assert app.screen.__class__.__name__ == "HelpScreen"
            await pilot.press("escape")
            assert app.screen.id == "screen-browse"
            await pilot.press("escape", "3")
            assert app.screen.id == "screen-library"

    asyncio.run(scenario())


def test_help_covers_every_section_and_browse_stays_small():
    library = guide_text("library")
    for label in ("the lyrics on your disk", "Update all songs", "Next list"):
        assert label in library
    assert "Download everything that waits" in guide_text("downloads")
    assert "It is saved at once" in guide_text("settings")
    letters = {binding.key for binding in JuiceLyricsApp.BINDINGS if len(binding.key) == 1 and binding.key.isalpha()}
    # Browse adds l and a. Everything else is in a menu.
    assert letters == {"m", "p", "r", "q"}


def test_fifty_result_page_remains_scrollable_at_realistic_terminal_sizes(tmp_path):
    results = tuple(_result(index, f"Visible Song {index}") for index in range(1, 51))

    async def scenario(size):
        app = _app(
            tmp_path,
            search=lambda settings, query, **kwargs: CataloguePage(results, 1, 50, 1485, 2, None),
        )
        async with app.run_test(size=size) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "visible")
            scroll = app.query_one("#browse-results-scroll", VerticalScroll)
            assert len(app.screen.results) == 50
            assert 5 <= scroll.size.height < 50
            assert scroll.max_scroll_y > 0
            assert app.query_one("#key-line").region.bottom <= app.screen.region.bottom

    for size in ((80, 24), (100, 30), (120, 40)):
        asyncio.run(scenario(size))


def test_filter_change_resets_pagination_to_first_page(tmp_path):
    calls = []

    def search(settings, query, **kwargs):
        calls.append(kwargs.copy())
        result = (_result(1, "Result"),)
        return CataloguePage(result, kwargs["page"], 50, 60, 2 if kwargs["page"] == 1 else None, 1 if kwargs["page"] > 1 else None)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "filter reset")
            await _until(pilot, lambda: calls[-1]["page"] == 2)

            app.query_one("#browse-era", Select).value = "DRFL"
            await pilot.pause()
            await app.screen._search_worker.wait()
            assert [call["page"] for call in calls if call["era"] == "DRFL"][0] == 1

    asyncio.run(scenario())


def test_stale_page_response_cannot_replace_new_first_page(tmp_path):
    page_two_started = Event()
    release_page_two = Event()

    def search(settings, query, **kwargs):
        if kwargs["page"] == 2:
            page_two_started.set()
            release_page_two.wait(timeout=5)
            return CataloguePage((_result(51, f"Page Two of {query}"),), 2, 50, 60, None, 1)
        return CataloguePage((_result(1, f"Fresh {query}"),), 1, 50, 60, 2, None)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "old")
            await asyncio.to_thread(page_two_started.wait, 2)

            field = app.query_one("#browse-query", Input)
            field.value = "new"
            field.focus()
            await pilot.press("enter")
            current = app.screen._search_worker
            assert current is not None
            await current.wait()
            await pilot.pause()
            assert "Fresh new" in _text(app, "#browse-results")

            release_page_two.set()
            await _until(pilot, lambda: len(app.screen.results) == 2)
            assert [song.title for song in app.screen.results] == ["Fresh new", "Page Two of new"]

    try:
        asyncio.run(scenario())
    finally:
        release_page_two.set()


def test_selector_keyboard_confirmation_uses_canonical_value(tmp_path):
    calls = []

    async def scenario():
        app = _app(tmp_path, search=lambda settings, query, **kwargs: calls.append(kwargs) or ())
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            category = app.query_one("#browse-category", Select)
            category.focus()
            await pilot.press("enter", "down", "down", "enter")
            await pilot.pause()
            worker = app.screen._search_worker
            assert worker is not None
            await worker.wait()
            assert category.value == "unreleased"
            assert calls[-1]["category"] == "unreleased"

    asyncio.run(scenario())


def test_filter_metadata_failure_disables_selectors_but_title_search_survives(tmp_path):
    calls = []

    def broken_filters(*args, **kwargs):
        raise RuntimeError("metadata endpoint unavailable")

    async def scenario():
        app = _app(
            tmp_path,
            search=lambda settings, query, **kwargs: calls.append(query) or (),
            filters=broken_filters,
        )
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            worker = app.screen._filters_worker
            assert worker is not None
            await worker.wait()
            await pilot.pause()
            assert app.query_one("#browse-category", Select).disabled
            assert app.query_one("#browse-era", Select).disabled
            assert "could not be loaded" in _text(app, "#browse-status")
            await _submit(app, pilot, "Rental")
            assert calls == ["Rental"]

    asyncio.run(scenario())


def test_add_to_queue_is_immediate_and_does_not_download(tmp_path):
    calls = []
    song = _result(1, "Rental")

    def planner(settings, selections):
        calls.append(selections)
        return QueueAddResult(QueueAddStatus.READY, "Ready", plan=_queue_plan(tmp_path, selections[0]))

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,), queue_plan=planner)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            browse = app.screen
            await pilot.press("a")
            await browse._queue_plan_worker.wait()
            await _wait_queue_add(browse, pilot)
            assert app.screen.id == "screen-browse"
            assert len(calls) == 1
            assert "not configured" in _text(app, "#browse-status")

    asyncio.run(scenario())


def test_a_downloads_the_song_straight_away_and_browse_stays_open(tmp_path):
    created, downloaded = [], []
    waiting = tuple(
        DownloadExecutionPlan(
            reference, reference[:-2], 0, "1", "Rental", None, tmp_path / "x.mp3",
            DownloadQueueItemStatus.QUEUED, DownloadExecutionAction.START,
        )
        for reference in ("old:0", "internal:0")
    )
    song = _result(1, "Rental")
    queued = DownloadQueueItem(
        reference="internal:0", song_id="1", title="Rental", artist="Juice WRLD",
        category="unreleased", era="DRFL", destination=tmp_path / "music" / "Rental.mp3",
        status=DownloadQueueItemStatus.QUEUED, bytes_written=0, expected_bytes=None,
        failure_stage=None, error=None, retryable=True,
        queued_at="2026-08-30T12:00:00+00:00",
    )

    def planner(settings, selections):
        return QueueAddResult(QueueAddStatus.READY, "Ready", plan=_queue_plan(tmp_path, selections[0]))

    def creator(plan):
        created.append(plan)
        return QueueAddResult(
            QueueAddStatus.ADDED, "Added 1 song to the download queue.", added_count=1, queue_references=("internal:0",)
        )

    def execute(settings, plan, **kwargs):
        downloaded.extend(song.reference for song in plan.eligible)
        return DownloadAllResult(DownloadBatchStatus.COMPLETED, "Downloaded 1 song", 1)

    def downloads():
        items = (queued,) if created else ()
        return DownloadQueueSnapshot(items, len(items), 0, 0, 0, 0)

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,), queue_plan=planner,
                   queue_add=creator, downloads=downloads)
        app.download_all_plan_provider = lambda settings: DownloadAllPlan(waiting, 0, 0, 0, 0)
        app.download_all_execution_provider = execute
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            browse = app.screen
            await pilot.press("a")
            await browse._queue_plan_worker.wait()
            await _wait_queue_add(browse, pilot)
            assert len(created) == 1
            await asyncio.to_thread(app.download_runner.wait, 5)
            # Only the new song starts. The one that already waited keeps waiting.
            assert downloaded == ["internal:0"]
            await pilot.press("4")
            await pilot.pause()
            if app.screen._refresh_worker is not None:
                await app.screen._refresh_worker.wait()
                await pilot.pause()
            assert app.screen.id == "screen-downloads"
            assert "Rental" in _text(app, "#downloads-list")
            await pilot.press("2")
            await pilot.pause()
            assert app.query_one("#browse-query", Input).value == "rental"
            assert _chosen(app) == "Rental"

    asyncio.run(scenario())


def test_add_to_queue_rejections_and_input_guard(tmp_path):
    plan_calls = []
    available = _result(1, "Available")
    unavailable = _result(2, "Unavailable", downloadable=False)

    def planner(settings, selections):
        plan_calls.append(selections[0].title)
        return QueueAddResult(QueueAddStatus.ALREADY_QUEUED, "Available is already in the queue.")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (available, unavailable), queue_plan=planner)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            field = app.query_one("#browse-query", Input)
            field.focus()
            await pilot.press("a")
            assert plan_calls == []
            category = app.query_one("#browse-category", Select)
            category.focus()
            await pilot.press("enter")
            assert category.expanded
            await pilot.press("a")
            assert plan_calls == []
            await pilot.press("escape")
            app.screen.set_focus(None)
            await pilot.press("a")
            await app.screen._queue_plan_worker.wait()
            await pilot.pause()
            assert "already in the queue" in _text(app, "#browse-status")
            await pilot.press("down", "a")
            assert plan_calls == ["Available"]
            assert "no audio to download" in _text(app, "#browse-status")

    asyncio.run(scenario())


def test_add_to_queue_store_failure_is_safe_and_slow_planning_does_not_block_navigation(tmp_path):
    started = Event()
    release = Event()
    song = _result(1, "Rental")
    created = []

    def slow_planner(settings, selections):
        started.set()
        release.wait(timeout=5)
        return QueueAddResult(QueueAddStatus.READY, "Ready", plan=_queue_plan(tmp_path, selections[0]))

    def create(plan):
        created.append(plan.items[0].item.title)
        return QueueAddResult(QueueAddStatus.ADDED, "Added 1 song.", added_count=1)

    async def navigation_scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,), queue_plan=slow_planner, queue_add=create)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            browse = app.screen
            await pilot.press("a")
            await asyncio.to_thread(started.wait, 2)
            await pilot.press("4")
            assert app.screen.id == "screen-downloads"
            release.set()
            await browse._queue_plan_worker.wait()
            # Leaving Browse does not drop the song.
            await _until(pilot, lambda: created == ["Rental"])
            assert app.screen.id == "screen-downloads"

    async def failure_scenario():
        planner = lambda settings, selections: QueueAddResult(
            QueueAddStatus.READY, "Ready", plan=_queue_plan(tmp_path, selections[0])
        )
        creator = lambda plan: QueueAddResult(
            QueueAddStatus.SAVE_FAILED, "Unable to save the queue: permission denied."
        )
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,), queue_plan=planner, queue_add=creator)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            browse = app.screen
            await pilot.press("a")
            await browse._queue_plan_worker.wait()
            await _wait_queue_add(browse, pilot)
            assert "permission denied" in _text(app, "#browse-status")
            assert app.screen.id == "screen-browse"

    try:
        asyncio.run(navigation_scenario())
        asyncio.run(failure_scenario())
    finally:
        release.set()


def test_space_ticks_songs_and_the_menu_ticks_or_unticks_all(tmp_path):
    songs = (_result(1, "First"), _result(2, "Second"), _result(3, "Unavailable", downloadable=False))

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: songs)
        async with app.run_test(size=(100, 30)) as pilot:
            browse = await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            assert NERD.unticked not in _text(app, "#browse-results")
            assert "a Download" in _text(app, "#key-line")
            # Ticking moves on, so several songs are quick.
            await pilot.press("space", "space")
            assert set(browse.marked) == {"1", "2"} and _chosen(app) == "Unavailable"
            assert [line[0] for line in _text(app, "#browse-results").splitlines()] == [NERD.ticked, NERD.ticked, NERD.unticked]
            assert "2 ticked" in _text(app, "#browse-status")
            assert "a Download 2" in _text(app, "#key-line")
            await pilot.press("up", "space")
            assert set(browse.marked) == {"1"}
            await pilot.press("enter", "u")
            await pilot.pause()
            assert browse.marked == {} and "ticked" not in _text(app, "#browse-status")
            await pilot.press("enter", "t")
            await pilot.pause()
            assert set(browse.marked) == {"1", "2"}

    asyncio.run(scenario())


def test_ticks_span_pages_but_search_and_filter_changes_clear_them(tmp_path):
    first = _result(1, "Page One")
    second = _result(51, "Page Two")

    def search(settings, query, **kwargs):
        page = kwargs["page"]
        return CataloguePage(
            (first,) if page == 1 else (second,),
            page,
            50,
            100,
            page + 1 if page < 2 else None,
            page - 1 if page > 1 else None,
        )

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test() as pilot:
            browse = await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            await pilot.press("space")
            await pilot.pause()
            assert set(browse.marked) == {"1"}
            await _until(pilot, lambda: len(browse.results) == 2)
            await pilot.press("end", "space")
            assert set(browse.marked) == {"1", "51"}
            query = app.query_one("#browse-query", Input)
            query.value = "changed"
            query.focus()
            await pilot.press("enter")
            await browse._search_worker.wait()
            await pilot.pause()
            assert browse.marked == {}

            browse.set_focus(None)
            await pilot.press("space")
            assert browse.marked
            category = app.query_one("#browse-category", Select)
            category.value = "unreleased"
            await pilot.pause()
            await browse._search_worker.wait()
            await pilot.pause()
            assert browse.marked == {}

    asyncio.run(scenario())


def test_batch_add_is_immediate_and_captures_stable_targets(tmp_path):
    songs = (_result(1, "First"), _result(2, "Second"), _result(9, "Already there"))
    created = []

    def planner(settings, selections):
        plan = _batch_plan(tmp_path, tuple(selections[:2]), extra=(
            QueueBatchAddItem("9", "Already there", QueueBatchAddItemStatus.ALREADY_QUEUED, "Already queued."),
        ))
        return QueueBatchAddResult(QueueBatchAddStatus.READY, "Ready", plan=plan)

    def creator(plan):
        created.append(plan)
        return QueueBatchAddResult(
            QueueBatchAddStatus.ADDED,
            "Added 2 songs · 1 already queued",
            plan=plan,
            added_count=2,
            added_song_ids=("1", "2"),
        )

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: songs, queue_plan=planner, queue_add=creator)
        async with app.run_test(size=(80, 24)) as pilot:
            browse = await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            await pilot.press("enter", "t")
            await pilot.press("a")
            await browse._queue_plan_worker.wait()
            await _wait_queue_add(browse, pilot)
            assert app.screen is browse
            assert len(created) == 1
            assert [item.song_id for item in created[0].eligible] == ["1", "2"]
            assert "Added 2 songs" in _text(app, "#browse-status")
            assert "1" not in browse.marked and "2" not in browse.marked

    asyncio.run(scenario())


def _session_media():
    from juice_lyrics.services.session_media import SessionAsset, SessionAssetKind, SongSessionMedia

    return SongSessionMedia(
        edits=(SessionAsset(SessionAssetKind.EDIT, "Rental [Session Edit].mp3",
                            "Session Edits/9. Death Race For Love (Sessions)/Rental [Session Edit].mp3", 14_064_182,
                            "9. Death Race For Love (Sessions)"),),
        files=(SessionAsset(SessionAssetKind.FILES, "Rental (ProTools).zip",
                            "Studio Sessions/9. Death Race For Love (Sessions)/Rental (ProTools).zip", 211_633_454,
                            "9. Death Race For Love (Sessions)"),),
    )


def test_details_and_song_info_list_session_media(tmp_path):
    song = _result(1, "Rental", downloadable=False)

    async def scenario():
        app = _app(
            tmp_path,
            search=lambda *args, **kwargs: (song,),
            details=lambda *args, **kwargs: _details(song),
            session_media=lambda settings, result: _session_media(),
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            await _until(pilot, lambda: "Rental (ProTools).zip" in _text(app, "#browse-details"))
            await pilot.press("enter", "i")
            await pilot.pause()
            shown = _text(app, "#song-info-fields")
            assert "Rental [Session Edit].mp3 · 13.4 MB" in shown
            assert "Rental (ProTools).zip · 201.8 MB" in shown

    asyncio.run(scenario())


def test_menu_downloads_session_media_when_song_audio_is_unavailable(tmp_path):
    from juice_lyrics.services.session_media import SessionAssetKind

    song = _result(1, "Rental", downloadable=False)
    plan_calls = []
    created = []

    def session_plan(settings, selections, kind):
        plan_calls.append((tuple(s.title for s in selections), kind))
        return QueueBatchAddResult(
            QueueBatchAddStatus.READY, "Ready",
            plan=QueueBatchAddPlan((QueueBatchAddItem("1", "Rental [Session Edit]", QueueBatchAddItemStatus.ELIGIBLE, "Ready",
                                                      _queue_plan(tmp_path, song).items[0]),)),
        )

    def creator(plan):
        created.append(plan)
        return QueueBatchAddResult(QueueBatchAddStatus.ADDED, "Added 1 song to Downloads.", plan=plan)

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,), queue_add=creator, session_plan=session_plan)
        async with app.run_test(size=(120, 40)) as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            browse = app.screen
            # `a` on a song without main audio queues its session edit directly.
            await pilot.press("a")
            await browse._queue_plan_worker.wait()
            await _wait_queue_add(browse, pilot)
            await pilot.press("enter", "s")
            await pilot.pause()
            await browse._queue_plan_worker.wait()
            await _wait_queue_add(browse, pilot)
            await pilot.press("enter", "f")
            await pilot.pause()
            await browse._queue_plan_worker.wait()
            await _wait_queue_add(browse, pilot)
            assert plan_calls == [
                (("Rental",), SessionAssetKind.EDIT),
                (("Rental",), SessionAssetKind.EDIT),
                (("Rental",), SessionAssetKind.FILES),
            ]
            assert len(created) == 3

    asyncio.run(scenario())


def test_a_very_large_download_asks_first(tmp_path):
    song = _result(1, "Rental")
    created = []

    def planner(settings, selections):
        plan = _queue_plan(tmp_path, song)
        big = replace(plan.items[0], item=replace(plan.items[0].item, expected_size=900 * 1024**2))
        return QueueAddResult(QueueAddStatus.READY, "Ready", plan=QueueAddPlan((big,)))

    def creator(plan):
        created.append(plan)
        return QueueAddResult(QueueAddStatus.ADDED, "Added 1 song.", added_count=1)

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (song,), queue_plan=planner, queue_add=creator)
        async with app.run_test() as pilot:
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            for answer, expected in (("enter", 0), ("y", 1)):
                await pilot.press("a")
                await _until(pilot, lambda: app.screen.__class__.__name__ == "ConfirmDialog")
                assert "900.0 MB" in _text(app, "#dialog-body")
                await pilot.press(answer)
                await pilot.pause(0.2)
                assert len(created) == expected

    asyncio.run(scenario())


def test_songs_in_the_music_folder_have_a_tick(tmp_path):
    songs = (_result(1, "First"), _result(2, "Second"))
    folder = tmp_path / "music" / "Sorted"
    folder.mkdir(parents=True)
    (folder / "Second.mp3").write_bytes(b"audio")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: songs)
        async with app.run_test(size=(120, 30)) as pilot:
            browse = await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            await _until(pilot, lambda: browse.owned)
            await pilot.pause()
            first, second = _text(app, "#browse-results").splitlines()
            assert f"Second {NERD.have}" in second and NERD.have not in first
            # A finished download shows up without searching again.
            (folder / "First.mp3").write_bytes(b"audio")
            app.invalidate_library_views()
            await _until(pilot, lambda: len(browse.owned) == 2)

    asyncio.run(scenario())


@pytest.mark.parametrize("notice", ["focus", "section", "search"])
def test_a_song_deleted_while_999_is_open_loses_its_tick(tmp_path, notice):
    songs = (_result(1, "First"), _result(2, "Second"))
    folder = tmp_path / "music"
    folder.mkdir()
    for name in ("First.mp3", "Second.mp3"):
        (folder / name).write_bytes(b"audio")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: songs)
        async with app.run_test(size=(120, 30)) as pilot:
            browse = await _open_browse(app, pilot)
            await _submit(app, pilot, "songs")
            await _until(pilot, lambda: len(browse.owned) == 2 and app._music_files is not None)
            (folder / "First.mp3").unlink()
            if notice == "focus":
                app.post_message(AppFocus())
            elif notice == "section":
                await pilot.press("4", "2")
            else:
                await _submit(app, pilot, "songs again")
            await _until(pilot, lambda: set(browse.owned) == {"2"})
            await pilot.pause()
            first, second = _text(app, "#browse-results").splitlines()
            assert NERD.have in second and NERD.have not in first

    asyncio.run(scenario())


def test_a_song_in_downloads_has_a_clock_and_plain_icons_need_no_special_font(tmp_path):
    songs = (_result(1, "First"), _result(2, "Second"))
    statuses = {"1": DownloadQueueItemStatus.QUEUED, "2": DownloadQueueItemStatus.FAILED}

    def downloads():
        items = tuple(
            DownloadQueueItem(
                reference=f"{song_id}:0", song_id=song_id, title="", artist=None, category=None, era=None,
                destination=tmp_path / "x.mp3", status=status, bytes_written=0, expected_bytes=None,
                failure_stage=None, error=None, retryable=False, queued_at="2026-08-30T12:00:00+00:00",
            )
            for song_id, status in statuses.items()
        )
        return DownloadQueueSnapshot(items, 1, 0, 0, 1, 0)

    async def scenario():
        for name, icons in (("nerd", NERD), ("plain", PLAIN)):
            app = _app(tmp_path, search=lambda *args, **kwargs: songs, downloads=downloads)
            app.settings.icons = name
            async with app.run_test(size=(120, 30)) as pilot:
                browse = await _open_browse(app, pilot)
                await _submit(app, pilot, "songs")
                await _until(pilot, lambda: browse.waiting)
                await pilot.pause()
                first, second = _text(app, "#browse-results").splitlines()
                assert f"First {icons.waiting}" in first and icons.waiting not in second
                assert "In Downloads" in _text(app, "#browse-details")

    asyncio.run(scenario())


def test_messages_appear_in_the_frame_and_never_as_a_pop_up(tmp_path):
    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: ())
        async with app.run_test(size=(120, 30)) as pilot:
            browse = await _open_browse(app, pilot)
            app.notify("Downloaded 3 songs", timeout=0.2)
            await pilot.pause()
            assert _text(app, "#download-note") == "Downloaded 3 songs"
            assert "Search" in _text(app, "#key-line")
            await pilot.pause(0.3)
            assert _text(app, "#download-note") == ""

            # Too long for the top line, so it takes the place of the keys.
            app.notify("A long message " * 6, severity="error", timeout=0.2)
            await pilot.pause()
            assert "A long message" in _text(app, "#key-line")
            await pilot.pause(0.3)
            assert "Search" in _text(app, "#key-line")
            assert browse is app.screen and not app._notifications

    asyncio.run(scenario())


def test_queue_for_later_waits_until_a_is_pressed_on_it(tmp_path):
    added, started, waiting = [], [], []
    song = _result(1, "Rental")
    item = DownloadQueueItem(
        reference="job:1", song_id="1", title="Rental", artist=None, category=None, era=None,
        destination=tmp_path / "Rental.mp3", status=DownloadQueueItemStatus.QUEUED, bytes_written=0,
        expected_bytes=None, failure_stage=None, error=None, retryable=True, queued_at="2026-08-30T12:00:00+00:00",
    )

    def creator(plan):
        waiting.append(item)
        return QueueAddResult(QueueAddStatus.ADDED, "Added 1 song", added_count=1, queue_references=("job:1",))

    async def scenario():
        app = _app(
            tmp_path, search=lambda *args, **kwargs: (song,), queue_add=creator,
            queue_plan=lambda settings, songs: QueueAddResult(QueueAddStatus.READY, "Ready", plan=_queue_plan(tmp_path, songs[0])),
            downloads=lambda: DownloadQueueSnapshot(tuple(waiting), len(waiting), 0, 0, 0, 0),
        )
        async with app.run_test(size=(120, 32)) as pilot:
            app.download_runner.add = added.append
            app.download_runner.start_waiting = lambda songs: started.append(songs) or True
            await _open_browse(app, pilot)
            await _submit(app, pilot, "rental")
            await pilot.press("enter", "w")
            await _until(pilot, lambda: app.screen.queued)
            assert added == [] and started == []
            assert "waiting in Downloads" in _text(app, "#browse-status")
            await pilot.press("a")
            assert started == [[("job:1", "1")]] and added == []

    asyncio.run(scenario())
