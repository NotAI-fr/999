"""Drive the real mpv against a local server. Skipped where mpv is missing."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from juice_lyrics.playback import MpvPlayer, PlaybackState, PlayerUnavailable

needs_mpv = pytest.mark.skipif(shutil.which("mpv") is None, reason="mpv is not installed")

# One silent MPEG-1 layer III frame: 128 kbps, 44.1 kHz, 417 bytes, 26 ms.
_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
_FRAME_SECONDS = 1152 / 44100


def _mp3(seconds: float) -> bytes:
    return _FRAME * round(seconds / _FRAME_SECONDS)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.requests: list[tuple[int, str | None]] = []
        super().__init__(("127.0.0.1", 0), _Handler)

    def url(self, name: str) -> str:
        return f"http://127.0.0.1:{self.server_port}/{name}"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        data = self.server.files.get(self.path.strip("/"))
        match = re.match(r"bytes=(\d+)-", self.headers.get("Range") or "")
        start = int(match[1]) if match else 0
        self.server.requests.append((start, self.headers.get("User-Agent")))
        if data is None:
            self.send_error(404)
            return
        self.send_response(206 if match else 200)
        if match:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        try:
            self.wfile.write(data[start:])
        except OSError:
            pass


@pytest.fixture
def server():
    instance = _Server({"long.mp3": _mp3(600), "other.mp3": _mp3(300), "short.mp3": _mp3(0.6)})
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    yield instance
    instance.shutdown()
    instance.server_close()


@pytest.fixture
def player():
    instance = MpvPlayer(extra_options=("--ao=null",), require_https=False)
    yield instance
    instance.close()


def _wait(check, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def _wait_state(player: MpvPlayer, state: PlaybackState) -> None:
    _wait(lambda: player.status.state is state)


@needs_mpv
def test_plays_pauses_and_resumes(server, player):
    seen = []
    player.listener = lambda status: seen.append(status.state)

    player.play(server.url("long.mp3"), title="Song")
    assert player.status.state is PlaybackState.LOADING
    _wait(lambda: player.status.position > 0.1)
    assert player.status.state is PlaybackState.PLAYING
    assert player.status.duration == pytest.approx(600, abs=2)
    assert seen[0] is PlaybackState.LOADING

    player.pause()
    _wait_state(player, PlaybackState.PAUSED)
    player.resume()
    _wait_state(player, PlaybackState.PLAYING)
    assert server.requests[0][1].startswith("999/")


@needs_mpv
def test_a_jump_requests_only_the_part_it_needs(server, player):
    player.play(server.url("long.mp3"))
    _wait_state(player, PlaybackState.PLAYING)
    player.seek(500)
    _wait(lambda: len(server.requests) > 1 and player.status.position > 500.1)

    size = len(server.files["long.mp3"])
    assert server.requests[-1][0] > size * 0.75


@needs_mpv
def test_finishing_a_song_reports_the_end_and_it_can_play_again(server, player):
    player.play(server.url("short.mp3"))
    _wait_state(player, PlaybackState.ENDED)
    assert player.status.position == player.status.duration
    player.play(server.url("short.mp3"))
    assert player.status.state is PlaybackState.LOADING
    _wait_state(player, PlaybackState.ENDED)


@needs_mpv
def test_a_missing_file_fails_and_the_next_song_still_plays(server, player):
    player.play(server.url("missing.mp3"))
    _wait_state(player, PlaybackState.FAILED)
    assert player.status.error
    player.play(server.url("long.mp3"))
    _wait_state(player, PlaybackState.PLAYING)
    assert player.status.error is None


@needs_mpv
def test_switching_songs_quickly_ends_on_the_last_one(server, player):
    for name in ("long.mp3", "missing.mp3", "long.mp3", "other.mp3"):
        player.play(server.url(name))
    _wait_state(player, PlaybackState.PLAYING)
    _wait(lambda: player.status.duration is not None)
    assert player.status.duration == pytest.approx(300, abs=2)
    time.sleep(0.2)
    assert player.status.state is PlaybackState.PLAYING


@needs_mpv
def test_stop_keeps_mpv_ready_and_close_ends_it(server, player):
    player.play(server.url("long.mp3"))
    _wait_state(player, PlaybackState.PLAYING)
    process = player._process
    player.stop()
    time.sleep(0.2)
    assert player.status.state is PlaybackState.IDLE
    assert process.poll() is None
    player.close()
    assert process.poll() is not None


@needs_mpv
def test_mpv_dying_is_reported_and_the_next_song_restarts_it(server, player):
    player.play(server.url("long.mp3"))
    _wait_state(player, PlaybackState.PLAYING)
    player._process.kill()
    _wait_state(player, PlaybackState.FAILED)
    player.play(server.url("long.mp3"))
    _wait_state(player, PlaybackState.PLAYING)


@needs_mpv
def test_mpv_quits_when_999_is_killed(server):
    script = textwrap.dedent(
        """
        import sys, time
        from juice_lyrics.playback import MpvPlayer
        player = MpvPlayer(extra_options=("--ao=null",), require_https=False)
        player.play(sys.argv[1])
        print(player._process.pid, flush=True)
        time.sleep(60)
        """
    )
    source = str(Path(__file__).resolve().parents[1] / "src")
    child = subprocess.Popen(
        [sys.executable, "-c", script, server.url("long.mp3")],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": source},
    )
    pid = int(child.stdout.readline())
    child.send_signal(signal.SIGKILL)
    child.wait()
    child.stdout.close()

    def gone() -> bool:
        try:
            # An orphan that nobody has collected yet is already dead ("Z").
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
        except OSError:
            return True

    _wait(gone)


def test_missing_mpv_says_what_to_install():
    player = MpvPlayer(executable="no-such-mpv")
    with pytest.raises(PlayerUnavailable, match="Install the mpv package"):
        player.play("https://example.com/song.mp3")
    assert player.status.state is PlaybackState.IDLE
    player.close()


@pytest.mark.parametrize("url", ["http://example.com/a.mp3", "file:///etc/passwd", "/tmp/a.mp3", "edl://a", "https://"])
def test_only_https_addresses_are_played(url):
    with pytest.raises(ValueError):
        MpvPlayer(executable="no-such-mpv").play(url)
