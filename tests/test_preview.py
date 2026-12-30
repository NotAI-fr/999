from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from juice_lyrics.config.settings import Settings
from juice_lyrics.playback import PlaybackState, PlaybackStatus, PlayerUnavailable
from juice_lyrics.services.catalogue import CatalogueSearchResult, LyricAvailability
from juice_lyrics.lyrics.timeline import LyricTimeline, site_timeline
from juice_lyrics.services.preview import LyricsState, PreviewPlayer, PreviewTrack, preview_track

TRACK = PreviewTrack(7, "Neon Rain", "JW3", "https://example.com/a.mp3", 214.0)


class FakePlayer:
    def __init__(self) -> None:
        self.listener = None
        self.status = PlaybackStatus()
        self.calls: list[tuple] = []
        self.error: Exception | None = None

    def set(self, **values) -> None:
        self.status = replace(self.status, **values)
        if self.listener:
            self.listener(self.status)

    def play(self, url, *, title=""):
        if self.error:
            raise self.error
        self.calls.append(("play", url, title))
        self.set(state=PlaybackState.LOADING, position=0.0, duration=None, error=None)

    def pause(self):
        self.calls.append(("pause",))

    def resume(self):
        self.calls.append(("resume",))

    def seek(self, seconds):
        self.calls.append(("seek", seconds))

    def stop(self):
        self.calls.append(("stop",))

    def close(self):
        self.calls.append(("close",))


@pytest.fixture
def setup():
    fake, seen = FakePlayer(), []
    return PreviewPlayer(seen.append, player_factory=lambda: fake), fake, seen


def _result(**values) -> CatalogueSearchResult:
    fields = dict(
        selection_index=1, song_id=7, title="Neon Rain", category="unreleased", era="JW3", length="3:34",
        artists=(), producers=(), media_path="Compilation/Neon Rain.mp3", lyrics=LyricAvailability.NONE,
        downloadable=True,
    )
    return CatalogueSearchResult(**{**fields, **values})


def test_track_uses_the_download_address():
    track = preview_track(Settings(), _result())
    assert track.url.endswith("/files/download/?path=Compilation/Neon%20Rain.mp3")
    assert (track.title, track.era, track.length) == ("Neon Rain", "JW3", 214.0)


@pytest.mark.parametrize("values", [{"downloadable": False}, {"media_path": None}])
def test_songs_without_audio_have_no_track(values):
    assert preview_track(Settings(), _result(**values)) is None


def test_catalogue_length_is_shown_until_the_file_answers(setup):
    player, fake, seen = setup
    player.play(TRACK)
    assert seen[-1].track == TRACK
    assert seen[-1].playback.duration == 214.0
    fake.set(state=PlaybackState.PLAYING, duration=213.4)
    assert seen[-1].playback.duration == 213.4


@pytest.mark.parametrize(
    ("state", "call"),
    [
        (PlaybackState.PLAYING, ("pause",)),
        (PlaybackState.BUFFERING, ("pause",)),
        (PlaybackState.PAUSED, ("resume",)),
        (PlaybackState.ENDED, ("play", TRACK.url, TRACK.title)),
        (PlaybackState.FAILED, ("play", TRACK.url, TRACK.title)),
    ],
)
def test_toggle_follows_the_state(setup, state, call):
    player, fake, _ = setup
    player.play(TRACK)
    fake.set(state=state)
    player.toggle()
    assert fake.calls[1:] == [call]


def test_seeking_stays_inside_the_song(setup):
    player, fake, _ = setup
    player.play(TRACK)
    fake.set(state=PlaybackState.PLAYING, duration=200.0, position=3.0)
    player.seek_by(-5)
    player.seek_by(5)
    player.seek_to(500)
    assert fake.calls[1:] == [("seek", 0.0), ("seek", 8.0), ("seek", 199.0)]


def test_stop_forgets_the_song_and_ignores_late_events(setup):
    player, fake, seen = setup
    player.play(TRACK)
    player.stop()
    assert seen[-1].track is None
    count = len(seen)
    fake.set(position=9.0)
    assert len(seen) == count
    player.toggle()
    assert fake.calls[-1] == ("stop",)


def test_missing_player_leaves_nothing_playing(setup):
    player, fake, _ = setup
    fake.error = PlayerUnavailable("Install mpv")
    with pytest.raises(PlayerUnavailable):
        player.play(TRACK)
    assert player.snapshot.track is None


def test_close_ends_the_player_and_is_safe_before_playing(setup):
    player, fake, _ = setup
    player.close()
    assert fake.calls == []
    player.play(TRACK)
    player.close()
    assert fake.calls[-1] == ("close",)
    assert player.snapshot.track is None


def test_shared_player_code_does_not_load_textual():
    source = str(Path(__file__).resolve().parents[1] / "src")
    code = "import sys, juice_lyrics.services.preview; sys.exit('textual' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], env={"PYTHONPATH": source}).returncode == 0


def _wait(ready) -> None:
    end = time.monotonic() + 3
    while not ready():
        assert time.monotonic() < end, "nothing happened"
        time.sleep(0.005)


@pytest.mark.parametrize(
    ("seconds", "line"), [(0, None), (4.99, None), (5, "First"), (9.9, "First"), (10, "Second"), (500, "Second")]
)
def test_timeline_finds_the_line_being_sung(seconds, line):
    assert site_timeline("[00:05.00]First\n[00:10.00]Second").line_at(seconds) == line


@pytest.mark.parametrize("mode", ["line", "word"])
def test_timeline_never_shows_word_stamps(mode):
    timeline = site_timeline("[00:01.62] <0:01.62>Hello <0:01.86>there", mode)
    assert "<" not in timeline.line_at(60) and "Hello" in timeline.line_at(60)


@pytest.mark.parametrize("raw", [None, "", "No stamps at all"])
def test_timeline_without_timed_lyrics_is_empty(raw):
    assert site_timeline(raw).line_at(10) is None


def _with_lyrics(loader):
    fake = FakePlayer()
    return PreviewPlayer(player_factory=lambda: fake, lyrics_loader=loader, lyrics_delay=0), fake


def test_lyrics_failure_leaves_the_song_playing():
    def broken(track):
        raise OSError("offline")

    player, fake = _with_lyrics(broken)
    player.play(TRACK)
    fake.set(state=PlaybackState.PLAYING)
    _wait(lambda: player.snapshot.lyrics is LyricsState.FAILED)
    assert player.snapshot.playback.state is PlaybackState.PLAYING


def test_late_lyrics_of_an_earlier_song_are_dropped():
    release, finished = threading.Event(), threading.Event()

    def loader(track):
        if track is TRACK:
            release.wait(3)
            finished.set()
            return LyricTimeline((("Old", 0),))
        return LyricTimeline((("New", 0),))

    entered = threading.Event()
    player, _ = _with_lyrics(lambda track: (entered.set(), loader(track))[1])
    player.play(TRACK)
    assert entered.wait(3)
    player.play(replace(TRACK, song_id=8))
    _wait(lambda: player.snapshot.line == "New")
    release.set()
    assert finished.wait(3)
    time.sleep(0.05)
    assert player.snapshot.line == "New"


def test_playing_a_finished_song_again_keeps_its_lyrics_and_neighbours():
    loads = []
    player, fake = _with_lyrics(lambda track: (loads.append(track), LyricTimeline((("Line", 0),)))[1])
    following = replace(TRACK, song_id=8, title="Next")
    player.play(TRACK, after=[following])
    _wait(lambda: player.snapshot.line == "Line")
    fake.set(state=PlaybackState.ENDED)
    player.toggle()
    assert player.snapshot.line == "Line" and loads == [TRACK]
    assert player.next() and player.snapshot.track == following
    assert not player.next()
    assert player.previous() and player.snapshot.track == TRACK
    assert not player.previous()
