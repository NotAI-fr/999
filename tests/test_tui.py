import asyncio
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from juice_lyrics.config.settings import Settings
from juice_lyrics.services import CatalogueFilterMetadata, CataloguePage, LibrarySnapshot, LibraryStatus, QueueSnapshot
from juice_lyrics.services.download_queue import DownloadQueueItem, DownloadQueueItemStatus, DownloadQueueSnapshot
from juice_lyrics.services.lyrics_news import save_news
from juice_lyrics.services.lyrics_updates import LyricsUpdate, LyricsUpdateKind, LyricsUpdateReport
from juice_lyrics.tui import JuiceLyricsApp
from juice_lyrics.tui.palette import DARK, LIGHT, contrast, from_terminal
from juice_lyrics.tui.terminal_colors import parse_answers
from juice_lyrics.tui.screens.base import NavigationItem
import pytest
from textual.color import Color
from textual.widgets import Button, Static


def _library_status(tmp_path: Path, **changes) -> LibraryStatus:
    values = {
        "library_path": tmp_path / "music",
        "track_count": 4,
        "embedded_synced_count": 2,
        "embedded_plain_count": 1,
        "missing_or_invalid_count": 1,
        "rmpc_lrc_count": 2,
        "new_or_changed_count": 1,
        "backup_count": 3,
        "warnings": (),
    }
    values.update(changes)
    return LibraryStatus(**values)


def _item(title: str, status=DownloadQueueItemStatus.QUEUED, **changes) -> DownloadQueueItem:
    values = {
        "reference": f"job-{title}:1", "song_id": title, "title": title, "artist": None, "category": None,
        "era": "JW3", "destination": None, "status": status, "bytes_written": 0, "expected_bytes": 100,
        "failure_stage": None, "error": None, "retryable": False, "queued_at": None,
    }
    return DownloadQueueItem(**{**values, **changes})


def _downloads(*items: DownloadQueueItem, completed=()) -> DownloadQueueSnapshot:
    count = lambda status: sum(item.status is status for item in items)
    return DownloadQueueSnapshot(
        items, count(DownloadQueueItemStatus.QUEUED), 0, 0, count(DownloadQueueItemStatus.FAILED),
        len(completed), tuple(completed),
    )


async def _settled(app, pilot) -> None:
    await app.workers.wait_for_complete()
    await pilot.pause()


async def _until(app, pilot, selector: str, words: str) -> None:
    for _ in range(100):
        if words in _rendered(app, selector):
            return
        await pilot.pause(0.02)
    raise AssertionError(_rendered(app, selector))


def _picked(app) -> str:
    return app.screen.cards[app.screen.selected].heading


def _queue_snapshot(**changes) -> QueueSnapshot:
    values = {
        "jobs": (),
        "total_job_count": 5,
        "active_job_count": 1,
        "pending_job_count": 1,
        "completed_job_count": 2,
        "failed_job_count": 1,
    }
    values.update(changes)
    return QueueSnapshot(**values)


def _app(tmp_path: Path, *, library=None, queue=None, **options) -> JuiceLyricsApp:
    return JuiceLyricsApp(
        Settings(music_dir=tmp_path / "music"),
        library_status_provider=library or (lambda settings: _library_status(tmp_path)),
        queue_snapshot_provider=queue or _queue_snapshot,
        catalogue_filters_provider=lambda *args, **kwargs: CatalogueFilterMetadata((), ()),
        **{"library_snapshot_provider": lambda settings: LibrarySnapshot(settings.music_dir, True, ()), **options},
    )


def _rendered(app: JuiceLyricsApp, selector: str) -> str:
    widget = app.query_one(selector)
    content = getattr(widget, "content", None)
    if content is None:
        content = getattr(widget, "renderable", None)
    # Static.render() returns a RichVisual whose repr is truncated, so read the
    # widget's content directly to get the full plain text.
    return str(content) if content is not None else str(widget.render())


def test_home_says_what_needs_you_and_opens_it(tmp_path):
    queue = _downloads(
        _item("One"), _item("Two"),
        completed=[_item("Newest", DownloadQueueItemStatus.COMPLETED, finished_at=datetime.now(timezone.utc).isoformat())],
    )

    async def scenario():
        app = _app(tmp_path, downloads_queue_provider=lambda: queue)
        async with app.run_test(size=(120, 40)) as pilot:
            await _settled(app, pilot)
            assert app.screen.id == "screen-home"
            assert _rendered(app, "#home-library") == "Your library\n\n4 songs\n1 without lyrics"
            assert "2 songs waiting" in _rendered(app, "#home-downloads")
            assert "Not compared with the site yet" in _rendered(app, "#home-lyrics")
            recent = _rendered(app, "#home-recent")
            assert "Newest" in recent and "JW3" in recent and "Today" in recent
            # The card that wants something is chosen until the user chooses.
            assert _picked(app) == "Downloads"
            await pilot.press("enter")
            assert app.screen.id == "screen-downloads"
            await pilot.press("1", "tab", "right")
            assert _picked(app) == "Your library"
            await pilot.press("shift+tab", "shift+tab", "shift+tab")
            assert _picked(app) == "Your library"
            await pilot.press("enter")
            assert app.screen.id == "screen-library"

    asyncio.run(scenario())


def test_a_search_on_home_runs_in_browse(tmp_path):
    asked = []

    def search(settings, query, **kwargs):
        asked.append((query, kwargs.get("category"), kwargs.get("era")))
        return CataloguePage((), 1, 50, 0, None, None)

    async def scenario():
        app = _app(tmp_path, catalogue_search_provider=search)
        async with app.run_test(size=(120, 40)) as pilot:
            for words in ("neon", "rain"):
                await pilot.press("1", "slash", *words, "enter")
                await _settled(app, pilot)
                assert app.screen.id == "screen-browse"
                assert app.query_one("#browse-query").value == words
                assert app.focused is None
            assert asked == [("neon", None, None), ("rain", None, None)]

    asyncio.run(scenario())


def test_home_looks_for_corrected_lyrics_when_it_is_time(tmp_path, monkeypatch):
    monkeypatch.setattr("juice_lyrics.tui.screens.home.check_is_due", lambda settings, news: news is None)
    path = tmp_path / "music" / "Song.mp3"
    kinds = (LyricsUpdateKind.CHANGED, LyricsUpdateKind.TIMING, LyricsUpdateKind.WORD_TIMED)
    updates = tuple(
        LyricsUpdate(path, f"Song {n}.mp3", f"Song {n}", str(n), kind, embedded_changed=True, lrc_changed=True)
        for n, kind in enumerate(kinds)
    )
    checks = []

    def check(settings, *, snapshot, progress):
        checks.append(snapshot)
        return LyricsUpdateReport(updates, len(updates), 0, 1, "per-song")

    async def scenario():
        for _start in range(2):  # The second time it was just checked.
            app = _app(tmp_path, lyrics_check_provider=check)
            async with app.run_test(size=(120, 40)) as pilot:
                await _settled(app, pilot)
                assert "2 songs were corrected on the site" in " ".join(_rendered(app, "#home-lyrics").split())
                assert len(checks) == 1 and _picked(app) == "New lyrics"
                if _start == 0:
                    await pilot.press("enter")
                    await _settled(app, pilot)
                    # Library shows the same answer without asking again.
                    assert app.screen.id == "screen-library" and len(app.screen.rows) == 3
                    assert len(checks) == 1

        def broken(settings, **kwargs):
            raise RuntimeError("away")

        save_news(Settings(music_dir=tmp_path / "music"), 0)
        app = _app(tmp_path, lyrics_check_provider=broken)
        async with app.run_test(size=(120, 40)) as pilot:
            await _settled(app, pilot)
            assert "Same as on the site" in _rendered(app, "#home-lyrics")
            await pilot.press("r")
            await _settled(app, pilot)
            assert "could not be reached" in _rendered(app, "#home-lyrics")

    asyncio.run(scenario())


def test_failed_downloads_and_an_empty_library(tmp_path):
    failed = _downloads(_item("Bad", DownloadQueueItemStatus.FAILED), _item("Next"))

    async def scenario():
        app = _app(
            tmp_path, downloads_queue_provider=lambda: failed,
            library=lambda settings: _library_status(tmp_path, track_count=0, missing_or_invalid_count=0),
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await _settled(app, pilot)
            assert "1 song did not download\n1 waiting" in _rendered(app, "#home-downloads")
            assert "No songs yet" in _rendered(app, "#home-library")

    asyncio.run(scenario())


def test_a_slow_library_does_not_hold_up_the_downloads(tmp_path):
    release = Event()

    def slow(settings):
        release.wait(timeout=5)
        return _library_status(tmp_path)

    async def scenario():
        app = _app(tmp_path, library=slow, downloads_queue_provider=lambda: _downloads(_item("One")))
        async with app.run_test() as pilot:
            await _until(app, pilot, "#home-downloads", "1 song waiting")
            assert "Loading" in _rendered(app, "#home-library")
            release.set()

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_home_shows_the_current_queue_when_you_come_back_to_it(tmp_path):
    waiting = [_item("One")]
    library_loads = []

    async def scenario():
        app = _app(
            tmp_path, library=lambda settings: library_loads.append(1) or _library_status(tmp_path),
            downloads_queue_provider=lambda: _downloads(*waiting),
        )
        async with app.run_test() as pilot:
            await _settled(app, pilot)
            assert "1 song waiting" in _rendered(app, "#home-downloads")
            await pilot.press("4")
            waiting.append(_item("Two"))
            await pilot.press("1")
            await _settled(app, pilot)
            assert "2 songs waiting" in _rendered(app, "#home-downloads")
            assert len(library_loads) == 1

    asyncio.run(scenario())


def test_refresh_reads_everything_again_and_keeps_the_newest_answer(tmp_path):
    started, release = Event(), Event()
    calls = 0

    def library(settings):
        nonlocal calls
        calls += 1
        number = calls
        if number == 2:
            started.set()
            release.wait(timeout=5)
        return _library_status(tmp_path, track_count=number)

    async def scenario():
        app = _app(tmp_path, library=library)
        async with app.run_test() as pilot:
            await _settled(app, pilot)
            assert "1 song\n" in _rendered(app, "#home-library")
            await pilot.press("r")
            await asyncio.to_thread(started.wait, 2)
            await pilot.press("r")
            await _until(app, pilot, "#home-library", "3 songs")
            release.set()
            await pilot.pause(0.05)
            assert "3 songs" in _rendered(app, "#home-library")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_keyboard_navigation_reaches_all_functional_screens(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("2")
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            assert app.query_one("#browse-query") is not None
            await pilot.press("3")
            await pilot.pause()
            assert app.screen.id == "screen-library"
            assert app.query_one("#library-tracks") is not None
            await pilot.press("5")
            await pilot.pause()
            assert app.screen.id == "screen-settings"
            assert app.query_one("#settings-downloads") is not None
            await pilot.press("4")
            await pilot.pause()
            assert app.screen.id == "screen-downloads"
            assert app.query_one("#downloads-list") is not None
            await pilot.press("1")
            await pilot.pause()
            assert app.screen.id == "screen-home"

    asyncio.run(scenario())


def test_navigation_buttons_are_excluded_from_tab_focus(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("tab")
            assert app.focused is None
            assert all(not item.can_focus for item in app.query("#primary-navigation NavigationItem"))

    asyncio.run(scenario())


def test_click_navigation_switches_and_active_indicator_follows_screen(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.query_one("#nav-home").has_class("-current")
            assert "1 Home" in _rendered(app, "#nav-home")
            assert "2 Browse" in _rendered(app, "#nav-browse")
            await pilot.click("#nav-browse")
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            assert app.query_one("#nav-browse").has_class("-current")
            assert not app.query_one("#nav-home").has_class("-current")
            assert app.focused is None
            await pilot.press("slash")
            assert app.focused is app.query_one("#browse-query")

    asyncio.run(scenario())


def test_initial_shell_and_navigation_are_responsive_during_slow_load(tmp_path):
    started = Event()
    release = Event()

    def slow_library(settings):
        started.set()
        assert release.wait(timeout=5)
        return _library_status(tmp_path)

    async def scenario():
        app = _app(tmp_path, library=slow_library)
        async with app.run_test() as pilot:
            await asyncio.to_thread(started.wait, 2)
            assert "Loading" in _rendered(app, "#home-library")
            assert app.screen.id == "screen-home"

            await pilot.press("2")
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            await pilot.press("1")
            await pilot.pause()
            assert app.screen.id == "screen-home"

            worker = app.screen._library_worker
            assert worker is not None and not worker.is_finished
            release.set()
            await worker.wait()
            await pilot.pause()
            assert "4 songs" in _rendered(app, "#home-library")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_q_exits_while_home_provider_is_still_loading(tmp_path):
    started = Event()
    release = Event()

    def slow_library(settings):
        started.set()
        release.wait(timeout=5)
        return _library_status(tmp_path)

    async def scenario():
        app = _app(tmp_path, library=slow_library)
        async with app.run_test() as pilot:
            await asyncio.to_thread(started.wait, 2)
            await pilot.press("q")
            assert not app.is_running
            release.set()

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_service_exceptions_are_visible_and_navigation_survives(tmp_path):
    def broken_library(settings):
        raise OSError("library directory is unavailable")

    def broken_queue():
        raise ValueError("queue data is malformed")

    async def scenario():
        app = _app(tmp_path, library=broken_library, queue=broken_queue)
        async with app.run_test() as pilot:
            await pilot.pause()
            await _settled(app, pilot)
            library = _rendered(app, "#home-library")
            assert "could not be read" in library and "library directory is unavailable" in library
            assert "could not be read" in _rendered(app, "#home-downloads")
            await pilot.press("2")
            await pilot.pause()
            assert app.screen.id == "screen-browse"

    asyncio.run(scenario())


def test_q_exits(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test() as pilot:
            await pilot.press("q")
            await pilot.pause()
            assert not app.is_running

    asyncio.run(scenario())


def test_shell_is_read_only_and_does_not_contact_api(tmp_path, monkeypatch):
    import juice_lyrics.api.client as api_client

    root = tmp_path / "isolated-xdg"
    monkeypatch.setattr(
        api_client,
        "api_get",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("API request made")),
    )

    async def scenario():
        app = _app(tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("2", "3", "4", "5", "1", "r")
            await pilot.pause()

    asyncio.run(scenario())
    assert not root.exists()
    assert not list(tmp_path.rglob("*.mp3"))
    assert not list(tmp_path.rglob("*.lrc"))
    assert not list(tmp_path.rglob("*.json"))
    assert not list(tmp_path.rglob("*.toml"))


def test_cli_parser_and_dispatch_accept_tui_without_changing_other_commands(monkeypatch):
    import juice_lyrics.cli as cli

    assert cli.build_parser().parse_args(["tui"]).command == "tui"
    assert cli.build_parser().parse_args(["status"]).command == "status"
    acquire = cli.build_parser().parse_args(["acquire", "jobs"])
    assert (acquire.command, acquire.action) == ("acquire", "jobs")

    called = []
    monkeypatch.setattr(cli, "command_tui", lambda settings: called.append(settings) or 0)
    assert cli.main(["--path", "/tmp/library", "tui"]) == 0
    assert called and called[0].music_dir == Path("/tmp/library")


def test_cards_are_stacked_in_a_narrow_terminal(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            assert "-narrow" in app.screen.classes
            await _settled(app, pilot)
            assert _rendered(app, "#home-library") == "Your library\n4 songs\n1 without lyrics"
            assert len({card.region.x for card in app.screen.cards}) == 1
            assert app.screen.cards[-1].region.bottom <= 18
            await pilot.press("5")
            await pilot.pause()
            assert app.screen.id == "screen-settings"

    asyncio.run(scenario())


@pytest.mark.parametrize("colors", [DARK, LIGHT])
def test_text_is_easy_to_read_on_every_layer(colors):
    _assert_readable(colors, colors["ground"])


def _assert_readable(colors, ground):
    for text in ("ink", "faint", "tint", "good", "bad"):
        for layer in (ground, colors["block"], colors["raised"], colors["picked"]):
            assert contrast(Color.parse(colors[text]), Color.parse(layer)) >= 4.5, (text, layer)


@pytest.mark.parametrize("background, foreground, blue, green, red", [
    ("#1e1e2e", "#cdd6f4", "#89b4fa", "#a6e3a1", "#f38ba8"),  # Catppuccin
    ("#002b36", "#839496", "#268bd2", "#859900", "#dc322f"),  # Solarized, low contrast
    ("#fbf1c7", "#3c3836", "#458588", "#98971a", "#cc241d"),  # Gruvbox light
    ("#000000", "#ffffff", "#0000ee", "#00cd00", "#cd0000"),  # xterm
])
def test_the_terminals_colours_are_used_and_stay_readable(background, foreground, blue, green, red):
    colors = from_terminal(dict(background=background, foreground=foreground, blue=blue, green=green, red=red))

    assert colors["ground"] == "ansi_default"
    _assert_readable(colors, background)
    assert len({background, colors["block"], colors["raised"], colors["picked"]}) == 4


def test_colours_that_read_well_are_taken_as_they_are():
    colors = from_terminal({"background": "#1e1e2e", "foreground": "#cdd6f4", "blue": "#89b4fa"})
    assert (colors["ink"], colors["tint"]) == ("#CDD6F4", "#89B4FA")
    assert from_terminal({"background": "#1e1e2e"}) is None


def test_terminal_answers_of_any_length_are_understood():
    answers = (
        b"\x1b]10;rgb:cdcd/d6d6/f4f4\x1b\\\x1b]11;rgb:1e/1e/2e\x07"
        b"\x1b]4;4;rgb:8989/b4b4/fafa\x07\x1b]4;7;rgb:ff/ff/ff\x07\x1b[?62;4c"
    )
    assert parse_answers(answers) == {"foreground": "#cdd6f4", "background": "#1e1e2e", "blue": "#89b4fa"}
    assert parse_answers(b"\x1b[?6c") == {}


def test_app_keeps_the_terminals_own_background(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        assert app.theme == "999-dark"
        app = _app(tmp_path, terminal_colors={"background": "#fbf1c7", "foreground": "#3c3836", "blue": "#458588"})
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.ansi_color and not app.current_theme.dark
            assert app.screen.styles.background.ansi == -1
            await pilot.press("m")
            await pilot.pause()
            assert app.screen.styles.background.is_transparent

    asyncio.run(scenario())


def test_all_colours_come_from_the_palette(tmp_path):
    css = _app(tmp_path).CSS.lower()

    assert not re.search(r"#[0-9a-f]{3}(?:[0-9a-f]{3})?\s*[;%]", css)
    assert "rgb(" not in css and "ansi_" not in css
    assert not {"$primary", "$secondary", "$accent"} & set(re.findall(r"\$[a-z-]+", css))


def test_navigation_is_plain_text_that_never_takes_the_focus():
    assert issubclass(NavigationItem, Static)
    assert not issubclass(NavigationItem, Button)
    assert NavigationItem.can_focus is False
