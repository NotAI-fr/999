from __future__ import annotations

import asyncio
from dataclasses import replace
import threading
from types import SimpleNamespace

import pytest

from juice_lyrics.config.settings import Settings
from juice_lyrics.playback import PlaybackState, PlaybackStatus, PlayerUnavailable
from juice_lyrics.services.catalogue import (
    CatalogueFilterMetadata, CataloguePage, CatalogueSearchResult, LyricAvailability,
)
from juice_lyrics.services.download_queue import (
    QueueBatchAddItem, QueueBatchAddItemStatus, QueueBatchAddPlan, QueueBatchAddResult, QueueBatchAddStatus,
)
from juice_lyrics.services.session_media import SessionAsset, SessionAssetKind, SongSessionMedia
from juice_lyrics.services.preview import PreviewSnapshot, PreviewTrack
from juice_lyrics.tui import JuiceLyricsApp
from juice_lyrics.tui.player_bar import PlayerBar, draw_bar

TRACK = PreviewTrack(1, "Neon Rain", "JW3", "https://example.com/a.mp3", 214.0)


class FakePlayer:
    def __init__(self) -> None:
        self.listener = None
        self.status = PlaybackStatus()
        self.calls: list[tuple] = []

    def set(self, **values) -> None:
        self.status = replace(self.status, **values)
        if self.listener:
            self.listener(self.status)

    def play(self, url, *, title=""):
        self.calls.append(("play", title))
        self.set(state=PlaybackState.LOADING, position=0.0)

    def pause(self):
        self.calls.append(("pause",))
        self.set(state=PlaybackState.PAUSED)

    def resume(self):
        self.calls.append(("resume",))
        self.set(state=PlaybackState.PLAYING)

    def seek(self, seconds):
        self.calls.append(("seek", round(seconds)))

    def stop(self):
        self.calls.append(("stop",))

    def close(self):
        self.calls.append(("close",))


def _result(index: int, title: str, path: str | None = "a") -> CatalogueSearchResult:
    return CatalogueSearchResult(
        selection_index=index, song_id=index, title=title, category="unreleased", era="JW3", length="3:20",
        artists=(), producers=(), media_path=f"{title}.mp3" if path else None, lyrics=LyricAvailability.NONE,
        downloadable=path is not None,
    )


def _app(tmp_path, player_factory, **providers) -> JuiceLyricsApp:
    results = (_result(1, "Neon Rain"), _result(2, "Broken Neon"), _result(3, "Lost", None))
    return JuiceLyricsApp(
        Settings(music_dir=tmp_path / "music"),
        catalogue_search_provider=lambda *a, **k: CataloguePage(results, 1, 50, 3, None, None),
        catalogue_filters_provider=lambda *a, **k: CatalogueFilterMetadata((), ()),
        catalogue_stats_provider=None,
        preview_player_factory=player_factory,
        **{
            "catalogue_details_provider": lambda settings, song_id: None,
            "session_media_provider": lambda settings, result: SongSessionMedia(),
            **providers,
        },
    )


async def _search(pilot) -> None:
    await pilot.press("2")
    await pilot.pause()
    await pilot.press("slash", "n", "enter")
    for _ in range(100):
        await pilot.pause(0.02)
        if pilot.app.screen.results:
            return
    raise AssertionError("no results")


async def _until(pilot, ready) -> None:
    for _ in range(150):
        if ready():
            return
        await pilot.pause(0.02)
    raise AssertionError("nothing happened")


def _plain(widget) -> str:
    content = getattr(widget, "content", None)
    return str(content if content is not None else widget.renderable)


def _run(tmp_path, scenario, *, size=(120, 34), player_factory=None, **providers):
    fake = FakePlayer()

    async def main():
        app = _app(tmp_path, player_factory or (lambda: fake), **providers)
        async with app.run_test(size=size) as pilot:
            await _search(pilot)
            await scenario(app, pilot, fake)

    asyncio.run(main())
    return fake


def test_l_plays_the_selected_song_and_pauses_it_again(tmp_path):
    async def scenario(app, pilot, fake):
        bar = app.screen.query_one(PlayerBar)
        assert not bar.display
        await pilot.press("l")
        fake.set(state=PlaybackState.PLAYING, position=61.0, duration=200.0)
        await pilot.pause()
        assert bar.display
        assert "Neon Rain" in _plain(bar) and "1:01" in _plain(bar) and "3:20" in _plain(bar)
        await pilot.press("l")
        await pilot.pause()
        assert "p Play" in _plain(bar)
        await pilot.press("down", "l")
        assert fake.calls == [("play", "Neon Rain"), ("pause",), ("play", "Broken Neon")]
        await pilot.pause()
        await pilot.press("up")
        assert "▶" in str(app.screen.query_one("#browse-results").render()).splitlines()[1]

    fake = _run(tmp_path, scenario)
    assert fake.calls[-1] == ("close",)


def test_player_keys_work_in_other_sections(tmp_path):
    async def scenario(app, pilot, fake):
        await pilot.press("l")
        fake.set(state=PlaybackState.PLAYING, position=60.0, duration=200.0)
        for section in "1345":
            await pilot.press(section)
            await pilot.pause()
            assert app.screen.query_one(PlayerBar).display
            assert "Neon Rain" in _plain(app.screen.query_one(PlayerBar))
        fake.calls.clear()
        await pilot.press("p", "p", "left", "right", "m", "x")
        await pilot.pause()
        assert fake.calls == [("pause",), ("resume",), ("seek", 55), ("seek", 65), ("stop",)]
        assert not app.screen.query_one(PlayerBar).display
        await pilot.press("2")
        await pilot.pause()
        assert not app.screen.query_one(PlayerBar).display

    _run(tmp_path, scenario)


def test_player_keys_are_ordinary_text_in_the_search_field(tmp_path):
    async def scenario(app, pilot, fake):
        await pilot.press("l")
        fake.calls.clear()
        await pilot.press("slash", "p", "l", "left", "X")
        assert app.screen.query_one("#browse-query").value.endswith("pXl")
        assert fake.calls == []

    _run(tmp_path, scenario)


def test_bar_can_be_clicked(tmp_path):
    async def scenario(app, pilot, fake):
        await pilot.press("l")
        fake.set(state=PlaybackState.PLAYING, position=10.0, duration=200.0)
        await pilot.pause()
        bar = app.screen.query_one(PlayerBar)
        layout = draw_bar(app.preview.snapshot, bar.content_size.width)
        fake.calls.clear()
        start, end = layout.timeline
        left, first_line = bar.content_region.x - bar.region.x, bar.content_region.y - bar.region.y
        await pilot.click(PlayerBar, offset=(left + (start + end) // 2, first_line))
        for button_start, _, _ in layout.buttons:
            await pilot.click(PlayerBar, offset=(left + button_start + 1, first_line + 1))
        await pilot.pause()
        assert [call[0] for call in fake.calls] == ["seek", "pause", "seek", "seek", "stop"]
        assert fake.calls[0][1] == pytest.approx(100, abs=3)

    _run(tmp_path, scenario)


def test_songs_without_audio_and_missing_mpv_explain_themselves(tmp_path):
    def missing():
        raise PlayerUnavailable("Listening needs mpv.")

    async def scenario(app, pilot, fake):
        await pilot.press("l")
        assert "needs mpv" in _plain(app.screen.query_one("#browse-status"))
        await pilot.press("end", "l")
        await _until(pilot, lambda: "no audio" in _plain(app.screen.query_one("#browse-status")))
        assert "no audio" in _plain(app.screen.query_one("#browse-status"))
        assert not app.screen.query_one(PlayerBar).display

    _run(tmp_path, scenario, player_factory=missing)


def test_small_terminal_keeps_results_and_bar_visible(tmp_path):
    async def scenario(app, pilot, fake):
        await pilot.press("l")
        await pilot.pause()
        assert app.screen.query_one("#browse-results-scroll").size.height >= 3
        bar = app.screen.query_one(PlayerBar)
        assert bar.region.bottom <= 24 and bar.size.height == 2
        assert "p Pause" in _plain(bar)

    _run(tmp_path, scenario, size=(80, 24))


@pytest.mark.parametrize("state", list(PlaybackState))
@pytest.mark.parametrize("width", [40, 76, 116, 200])
@pytest.mark.parametrize("title", ["Neon Rain", "A very long title " * 5, "ネオンの雨" * 8])
def test_both_lines_always_fill_the_width_exactly(state, width, title):
    status = PlaybackStatus(state, 214.0, 214.0, 230.0, "Could not play this song.")
    layout = draw_bar(PreviewSnapshot(replace(TRACK, title=title), status), width)
    first, second = layout.text.split("\n")
    assert (first.cell_len, second.cell_len) == (width, width)
    assert layout.buttons[-1][1] == width


def test_bar_shows_the_current_lyric_line(tmp_path):
    def details(settings, song_id):
        return SimpleNamespace(synced_lyrics="[00:05.00]First line\n[00:10.00]Second line")

    async def scenario(app, pilot, fake):
        await pilot.press("l")
        fake.set(state=PlaybackState.PLAYING, position=6.0, duration=200.0)
        bar = app.screen.query_one(PlayerBar)
        await _until(pilot, lambda: "First line" in _plain(bar))
        fake.set(position=11.0)
        await _until(pilot, lambda: "Second line" in _plain(bar))
        await pilot.press("m", "n")
        assert "Second line" not in _plain(bar)

    _run(tmp_path, scenario, catalogue_details_provider=details)


def test_next_and_previous_follow_the_results(tmp_path):
    async def scenario(app, pilot, fake):
        await pilot.press("l", "m", "n", "m", "n", "m", "b", "m", "b")
        await pilot.pause()
        # The third song has no audio, so there is nothing after the second.
        assert [call[1] for call in fake.calls] == ["Neon Rain", "Broken Neon", "Neon Rain"]
        assert app.screen.selected_index == 0

    _run(tmp_path, scenario)


@pytest.mark.parametrize("already", [False, True])
def test_the_more_menu_downloads_the_playing_song_and_not_the_selected_one(tmp_path, already):
    added = []

    def plan(settings, selections):
        item = QueueBatchAddItem(selections[0].song_id, selections[0].title, QueueBatchAddItemStatus.ELIGIBLE, "ok")
        if already:
            return QueueBatchAddResult(QueueBatchAddStatus.NOTHING_TO_ADD, "Already in Downloads.")
        return QueueBatchAddResult(QueueBatchAddStatus.READY, "Ready", plan=QueueBatchAddPlan((item,)))

    def add(plan):
        added.extend(item.title for item in plan.items)
        return QueueBatchAddResult(QueueBatchAddStatus.ADDED, "Added", plan=plan, added_count=1)

    async def scenario(app, pilot, fake):
        await pilot.press("l", "down", "3", "m", "a")
        await _until(pilot, lambda: app._queueing_track is None)
        await pilot.pause()
        assert added == ([] if already else ["Neon Rain"])

    _run(tmp_path, scenario, queue_plan_provider=plan, queue_add_provider=add)


def test_song_without_main_audio_plays_its_session_edit(tmp_path):
    edit = SessionAsset(SessionAssetKind.EDIT, "Lost.mp3", "Session Edits/Lost.mp3", 1, None)

    async def scenario(app, pilot, fake):
        await pilot.press("end", "l")
        await _until(pilot, lambda: fake.calls)
        assert fake.calls == [("play", "Lost (session edit)")]
        fake.set(state=PlaybackState.PLAYING)
        await pilot.press("l")
        assert fake.calls[-1] == ("pause",)
        await pilot.press("m", "b")
        assert fake.calls[-1] == ("play", "Broken Neon")

    _run(tmp_path, scenario, session_media_provider=lambda settings, result: SongSessionMedia(edits=(edit,)))


def test_choosing_another_song_cancels_a_session_edit_lookup(tmp_path):
    release = threading.Event()
    edit = SessionAsset(SessionAssetKind.EDIT, "Lost.mp3", "Session Edits/Lost.mp3", 1, None)

    def slow(settings, result):
        release.wait(5)
        return SongSessionMedia(edits=(edit,))

    async def scenario(app, pilot, fake):
        await pilot.press("end", "l", "home", "l")
        release.set()
        await pilot.pause(0.2)
        assert fake.calls == [("play", "Neon Rain")]

    _run(tmp_path, scenario, session_media_provider=slow)


def test_esc_closes_the_player_after_windows_and_fields(tmp_path):
    async def scenario(app, pilot, fake):
        await pilot.press("l")
        fake.set(state=PlaybackState.PLAYING, position=1.0, duration=200.0)
        await pilot.pause()
        bar = app.screen.query_one(PlayerBar)
        for keys in (("enter", "escape"), ("m", "escape"), ("slash", "escape"), ("enter", "i", "escape")):
            await pilot.press(*keys)
            await pilot.pause()
            assert bar.display and app.screen.id == "screen-browse"
        await pilot.press("escape")
        await pilot.pause()
        assert not bar.display and ("stop",) in fake.calls

    _run(tmp_path, scenario)
