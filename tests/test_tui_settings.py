import asyncio
from pathlib import Path
import sys
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from textual.widgets import Input

from juice_lyrics.config.edit import save_option

from juice_lyrics.config.settings import Settings
from juice_lyrics.services import (
    CatalogueFilterMetadata,
    IntegrationSnapshot,
    IntegrationStatus,
    LibrarySnapshot,
    LibraryStatus,
    QueueSnapshot,
    SettingValue,
    SettingsPath,
    SettingsSnapshot,
    SettingsSource,
)
from juice_lyrics.tui import JuiceLyricsApp
from juice_lyrics.tui.row_list import RowList
from juice_lyrics.tui.screens.settings import OPTIONS


def _snapshot(
    tmp_path: Path,
    *,
    config_exists: bool = True,
    integration: IntegrationStatus = IntegrationStatus.DETECTED_CONFIGURED,
    suffix: str = "",
) -> SettingsSnapshot:
    config = tmp_path / f"config{suffix}.toml"
    music = tmp_path / f"music{suffix}"
    values = (
        SettingValue("music_dir", "Music directory", music, Path("/default/music"), SettingsSource.CONFIG),
        SettingValue("external_lyrics", "External lyrics", "Beside each song (.lrc)", "Beside each song (.lrc)", SettingsSource.DEFAULT),
        SettingValue("lyrics_dir", "Legacy lyrics_dir (deprecated)", tmp_path / "lyrics", tmp_path / "lyrics", SettingsSource.CONFIG),
        SettingValue("api_base", "API base URL", "https://api.example", "https://default.example", SettingsSource.DEFAULT),
        SettingValue("timeout", "Request timeout", 20, 20, SettingsSource.DEFAULT),
        SettingValue("delay", "Request delay", 0.15, 0.15, SettingsSource.CONFIG),
        SettingValue("duration_tolerance", "Duration tolerance", 3.0, 3.0, SettingsSource.RUNTIME_OVERRIDE),
        SettingValue("cache_ttl_hours", "Cache TTL", 24.0, 24.0, SettingsSource.DEFAULT),
    )
    paths = (
        SettingsPath("music", "Music library", music, True),
        SettingsPath("cache", "API cache", tmp_path / "cache", True),
        SettingsPath("state", "Library state", tmp_path / "data" / "state.json", False),
        SettingsPath("backups", "Backups", tmp_path / "data" / "backups", False),
        SettingsPath("jobs", "Acquisition jobs", tmp_path / "data" / "jobs.json", True),
        SettingsPath("config", "Application config", config, config_exists),
        SettingsPath("rmpc_config", "rmpc config", tmp_path / "rmpc" / "config.ron", integration is IntegrationStatus.DETECTED_CONFIGURED),
    )
    details = {
        IntegrationStatus.DETECTED_CONFIGURED: "rmpc is detected and configured.",
        IntegrationStatus.DETECTED_NOT_CONFIGURED: "rmpc is detected but not configured.",
        IntegrationStatus.NOT_DETECTED: "rmpc was not found in PATH.",
        IntegrationStatus.UNABLE_TO_INSPECT: "Unable to inspect rmpc.",
    }
    return SettingsSnapshot(
        config_path=config,
        config_exists=config_exists,
        values=values,
        paths=paths,
        rmpc=IntegrationSnapshot(
            integration,
            Path("/usr/bin/rmpc") if integration in {IntegrationStatus.DETECTED_CONFIGURED, IntegrationStatus.DETECTED_NOT_CONFIGURED} else None,
            tmp_path / "rmpc" / "config.ron",
            integration is not IntegrationStatus.NOT_DETECTED,
            integration is IntegrationStatus.DETECTED_CONFIGURED,
            details[integration],
        ),
        application_version="1.4.0",
        limitations=(
            "Local library scanning supports MP3, FLAC, and M4A files.",
            "FLAC and M4A timing use adjacent LRC; embedded lyrics are plain text.",
        ),
    )


def _app(tmp_path: Path, *, provider=None, saver=None, settings=None) -> JuiceLyricsApp:
    config = tmp_path / "config.toml"
    return JuiceLyricsApp(
        settings or Settings(music_dir=tmp_path / "music"),
        library_status_provider=lambda settings: LibraryStatus(settings.music_dir, 0, 0, 0, 0, 0, 0, 0, ()),
        queue_snapshot_provider=lambda: QueueSnapshot((), 0, 0, 0, 0, 0),
        catalogue_filters_provider=lambda *args, **kwargs: CatalogueFilterMetadata((), ()),
        library_snapshot_provider=lambda settings: LibrarySnapshot(Path(settings.music_dir), True, ()),
        settings_snapshot_provider=provider or (lambda settings: _snapshot(tmp_path)),
        settings_saver=saver or (lambda key, value: save_option(key, value, config)),
    )


def _text(app: JuiceLyricsApp, selector: str) -> str:
    widget = app.query_one(selector)
    return str(getattr(widget, "content", None) or widget.renderable)


def _config(tmp_path: Path) -> dict:
    return tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))


async def _choose(pilot, app, key: str) -> None:
    names = [option.key for option in OPTIONS]
    await pilot.press("home", *["down"] * names.index(key))
    assert app.screen.selected.key == key


def test_settings_change_in_place_and_are_saved(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("m", "s")
            assert app.screen.id == "screen-settings"
            assert "Start downloads at once" in _text(app, "#settings-downloads")
            assert not (tmp_path / "config.toml").exists()

            await _choose(pilot, app, "start_downloads")
            await pilot.press("enter")
            assert app.settings.start_downloads is False and _config(tmp_path) == {"start_downloads": False}
            assert _text(app, "#settings-downloads").splitlines()[1].endswith("Off")

            await _choose(pilot, app, "ask_above_mb")
            await pilot.press("enter")
            assert app.screen.index == 2  # What it is now.
            await pilot.press("1")
            assert app.settings.ask_above_mb == 100
            await _choose(pilot, app, "word_lyrics")
            await pilot.press("space")
            assert app.settings.word_lyrics == "word"
            # Closing the list without choosing changes nothing.
            await _choose(pilot, app, "check_lyrics")
            await pilot.press("enter", "escape")
            assert _config(tmp_path) == {"start_downloads": False, "ask_above_mb": 100, "word_lyrics": "word"}

    asyncio.run(scenario())


def test_colours_and_icons_wait_for_the_next_start(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("5")
            await _choose(pilot, app, "icons")
            await pilot.press("enter")
            assert _config(tmp_path) == {"icons": "plain"} and app.settings.icons == "nerd"
            assert "Plain" in _text(app, "#settings-look")
            assert "next time" in _text(app, "#settings-about")
            await pilot.press("enter")
            assert _config(tmp_path) == {"icons": "nerd"}

    asyncio.run(scenario())
    assert _app(tmp_path, settings=Settings(colors="light")).theme == "999-light"


def test_the_music_folder_must_exist_and_library_follows_it(tmp_path):
    other = tmp_path / "other"
    other.mkdir()

    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("3", "5", "home", "enter")
            field = app.screen.query_one(Input)
            for wrong in ("", "relative", str(tmp_path / "missing")):
                field.value = wrong
                await pilot.press("enter")
                assert app.screen.query_one("#folder-note").has_class("-error")
            field.value = str(other)
            await pilot.press("enter")
            assert app.screen.id == "screen-settings"
            assert app.settings.music_dir == other and _config(tmp_path) == {"music_dir": str(other)}
            await pilot.press("3")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.screen.snapshot.library_path == other

    asyncio.run(scenario())


def test_the_music_folder_stays_while_files_are_written(tmp_path, monkeypatch):
    monkeypatch.setattr(JuiceLyricsApp, "why_folder_must_stay", lambda app: "Songs are downloading.")

    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("5", "home", "enter")
            assert app.screen.id == "screen-settings"
            assert _text(app, "#settings-about") == "Songs are downloading."

    asyncio.run(scenario())


def test_a_setting_that_cannot_be_saved_stays_as_it_was(tmp_path):
    def broken(key, value):
        raise RuntimeError("Could not write config.toml")

    async def scenario():
        app = _app(tmp_path, saver=broken)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("5")
            await _choose(pilot, app, "start_downloads")
            await pilot.press("enter")
            assert app.settings.start_downloads is True
            assert _text(app, "#settings-about") == "Could not write config.toml"

    asyncio.run(scenario())


def test_escape_goes_back_to_the_section_before(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test() as pilot:
            await pilot.press("4", "5", "escape")
            assert app.screen.id == "screen-downloads"
            await pilot.press("1", "m", "s", "escape")
            assert app.screen.id == "screen-home"

    asyncio.run(scenario())


def test_advanced_shows_what_only_the_file_can_change(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("5", "m", "d")
            await app.workers.wait_for_complete()
            await pilot.pause()
            fields = dict(app.screen._fields)
            assert fields["Site"] == "https://api.example (default)"
            assert fields["Pause"] == "0.15 seconds"
            assert fields["Known songs"].endswith("(not there yet)")
            assert "Music directory" not in fields

    asyncio.run(scenario())


def test_every_setting_can_be_reached_in_a_small_window(tmp_path):
    async def scenario():
        app = _app(tmp_path)
        async with app.run_test(size=(60, 20)) as pilot:
            await pilot.press("5")
            for _ in OPTIONS:
                await pilot.pause()
                group = next(rows for rows in app.screen.query(RowList) if rows.selected is not None)
                scroll = app.query_one("#settings-scroll")
                assert scroll.region.y <= group.region.y + group.selected < scroll.region.bottom
                await pilot.press("down")

    asyncio.run(scenario())
