import asyncio
from pathlib import Path
import re
import sys
from threading import Event
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from juice_lyrics.config.settings import Settings
from juice_lyrics.services import CatalogueFilterMetadata, LibraryStatus, QueueSnapshot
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
        **options,
    )


def _rendered(app: JuiceLyricsApp, selector: str) -> str:
    widget = app.query_one(selector)
    content = getattr(widget, "content", None)
    if content is None:
        content = getattr(widget, "renderable", None)
    # Static.render() returns a RichVisual whose repr is truncated, so read the
    # widget's content directly to get the full plain text.
    return str(content) if content is not None else str(widget.render())


def test_app_starts_renders_injected_snapshots_and_exits(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert app.screen.id == "screen-dashboard"
            library = _rendered(app, "#library-data")
            queue = _rendered(app, "#queue-data")
            assert str(tmp_path / "music") in library
            assert "Audio tracks         4" in library
            assert "Synced lyrics        2" in library
            assert "Plain lyrics         1" in library
            assert "Missing / invalid    1" in library
            assert "New / changed        1" in library
            assert "Backups              3" in library
            assert "rmpc LRC files       2" in library
            assert "1 song ready to download" in queue
            assert "Press 4 to Downloads" in queue
            assert "jobs" not in queue.lower()

    asyncio.run(scenario())


def test_slow_dashboard_library_does_not_delay_queue_summary(tmp_path):
    library_started = Event()
    release_library = Event()
    queue_called = Event()

    def slow_library(settings):
        library_started.set()
        assert release_library.wait(timeout=5)
        return _library_status(tmp_path)

    def quick_queue():
        queue_called.set()
        return _queue_snapshot()

    async def scenario():
        app = _app(tmp_path, library=slow_library, queue=quick_queue)
        async with app.run_test() as pilot:
            assert await asyncio.to_thread(library_started.wait, 2)
            start = perf_counter()
            ready = await asyncio.to_thread(queue_called.wait, 0.3)
            print(f"dashboard queue-ready={perf_counter() - start:.4f}s ready={ready}")
            assert ready
            await pilot.pause()
            assert "1 song ready to download" in _rendered(app, "#queue-data")
            assert "Loading library status" in _rendered(app, "#library-data")

    try:
        asyncio.run(scenario())
    finally:
        release_library.set()


def test_dashboard_shows_the_current_queue_when_you_come_back_to_it(tmp_path):
    waiting = 1
    library_loads = []

    def library(settings):
        library_loads.append(settings)
        return _library_status(tmp_path)

    async def scenario():
        nonlocal waiting
        app = _app(tmp_path, library=library, queue=lambda: _queue_snapshot(pending_job_count=waiting))
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "1 song ready to download" in _rendered(app, "#queue-data")

            await pilot.press("4")
            await pilot.pause()
            waiting = 3
            await pilot.press("1")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "3 songs ready to download" in _rendered(app, "#queue-data")
            assert len(library_loads) == 1

    asyncio.run(scenario())


def test_dashboard_renders_empty_library_and_queue(tmp_path):
    async def scenario():
        app = _app(
            tmp_path,
            library=lambda settings: _library_status(
                tmp_path,
                track_count=0,
                embedded_synced_count=0,
                embedded_plain_count=0,
                missing_or_invalid_count=0,
                rmpc_lrc_count=0,
                new_or_changed_count=0,
                backup_count=0,
            ),
            queue=lambda: _queue_snapshot(
                total_job_count=0,
                active_job_count=0,
                pending_job_count=0,
                completed_job_count=0,
                failed_job_count=0,
            ),
        )
        async with app.run_test() as pilot:
            await pilot.pause()
            assert "Audio tracks         0" in _rendered(app, "#library-data")
            assert "Search for songs in Browse" in _rendered(app, "#queue-data")
            assert "Press 2 to Browse" in _rendered(app, "#queue-data")

    asyncio.run(scenario())

    async def failed_scenario():
        app = _app(
            tmp_path,
            queue=lambda: _queue_snapshot(
                total_job_count=1,
                active_job_count=0,
                pending_job_count=0,
                completed_job_count=0,
                failed_job_count=1,
            ),
        )
        async with app.run_test() as pilot:
            await pilot.pause()
            assert "1 song needs attention" in _rendered(app, "#queue-data")
            assert "Press 4 to Downloads" in _rendered(app, "#queue-data")

    asyncio.run(failed_scenario())


def test_refresh_calls_both_services_again(tmp_path):
    calls = {"library": 0, "queue": 0}

    def library(settings):
        calls["library"] += 1
        return _library_status(tmp_path, track_count=calls["library"])

    def queue():
        calls["queue"] += 1
        return _queue_snapshot(total_job_count=calls["queue"])

    async def scenario():
        app = _app(tmp_path, library=library, queue=queue)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert calls == {"library": 1, "queue": 1}
            await pilot.press("r")
            await pilot.pause()
            assert calls == {"library": 2, "queue": 2}
            assert "Audio tracks         2" in _rendered(app, "#library-data")
            assert "1 song ready to download" in _rendered(app, "#queue-data")

    asyncio.run(scenario())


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
            assert app.query_one("#settings-configuration") is not None
            await pilot.press("4")
            await pilot.pause()
            assert app.screen.id == "screen-downloads"
            assert app.query_one("#download-queue") is not None
            await pilot.press("1")
            await pilot.pause()
            assert app.screen.id == "screen-dashboard"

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
            assert app.query_one("#nav-dashboard").has_class("-current")
            assert "1 Home" in _rendered(app, "#nav-dashboard")
            assert "2 Browse" in _rendered(app, "#nav-browse")
            await pilot.click("#nav-browse")
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            assert app.query_one("#nav-browse").has_class("-current")
            assert not app.query_one("#nav-dashboard").has_class("-current")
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
            assert "Loading library status" in _rendered(app, "#library-data")
            assert app.screen.id == "screen-dashboard"

            await pilot.press("2")
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            await pilot.press("1")
            await pilot.pause()
            assert app.screen.id == "screen-dashboard"

            worker = app.screen._refresh_worker
            assert worker is not None and not worker.is_finished
            release.set()
            await worker.wait()
            await pilot.pause()
            assert "Audio tracks         4" in _rendered(app, "#library-data")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_refresh_uses_background_worker_and_supersedes_loading_state(tmp_path):
    refresh_started = Event()
    release = Event()
    calls = 0

    def library(settings):
        nonlocal calls
        calls += 1
        if calls == 2:
            refresh_started.set()
            assert release.wait(timeout=5)
        return _library_status(tmp_path, track_count=calls)

    async def scenario():
        app = _app(tmp_path, library=library)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert "Audio tracks         1" in _rendered(app, "#library-data")
            await pilot.press("r")
            await asyncio.to_thread(refresh_started.wait, 2)
            assert "Loading library status" in _rendered(app, "#library-data")
            await pilot.press("r")
            current_worker = app.screen._refresh_worker
            assert current_worker is not None
            await current_worker.wait()
            await pilot.pause()
            assert "Audio tracks         3" in _rendered(app, "#library-data")
            await pilot.press("4")
            await pilot.pause()
            assert app.screen.id == "screen-downloads"
            await pilot.press("1")
            release.set()
            await pilot.pause()
            assert "Audio tracks         3" in _rendered(app, "#library-data")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_q_exits_while_dashboard_provider_is_still_loading(tmp_path):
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
            assert "library directory is unavailable" in _rendered(app, "#library-error")
            assert "Press 5 for Settings" in _rendered(app, "#library-data")
            assert "queue data is malformed" in _rendered(app, "#queue-error")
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


def test_narrow_terminal_uses_single_column_dashboard(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            assert "-narrow" in app.screen.classes
            assert "Audio tracks         4" in _rendered(app, "#library-data")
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
