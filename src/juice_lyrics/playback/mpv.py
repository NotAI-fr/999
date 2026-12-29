"""Play audio through a hidden ``mpv`` process.

mpv is optional and only started by the first :meth:`MpvPlayer.play`. It gets
one end of a private socket pair (``--input-ipc-client``) instead of a socket
file, and it quits by itself when that connection closes. Music therefore
stops even when 999 is killed.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
from collections.abc import Sequence
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from .. import __version__
from .base import PlaybackState, PlaybackStatus, PlayerUnavailable, StatusListener

MPV_MISSING = "Listening needs mpv. Install the mpv package, then try again."
_LOAD_FAILED = "Could not play this song."
_PLAYER_STOPPED = "mpv stopped unexpectedly."

_OPTIONS = (
    "--idle=yes",
    # The user's own mpv settings and scripts must not change how 999 behaves.
    "--no-config",
    "--load-scripts=no",
    "--ytdl=no",
    "--autoload-files=no",
    "--no-video",
    "--no-terminal",
    "--audio-client-name=999",
    # Audio stays in memory, a little ahead of what is heard.
    "--cache=yes",
    "--cache-on-disk=no",
    "--cache-secs=30",
    "--demuxer-max-back-bytes=32MiB",
    # Without this, a jump in an MP3 downloads everything in between.
    "--demuxer-lavf-o=fflags=+fastseek",
    # The site refuses some default client names.
    f"--user-agent=999/{__version__}",
)
_OBSERVED = ("time-pos", "duration", "pause", "paused-for-cache", "demuxer-cache-time")


class MpvPlayer:
    """Control one hidden mpv process. Safe to call from any thread."""

    def __init__(
        self,
        listener: StatusListener | None = None,
        *,
        executable: str = "mpv",
        extra_options: Sequence[str] = (),
        require_https: bool = True,
    ) -> None:
        self.listener = listener
        self._executable = executable
        self._extra_options = tuple(extra_options)
        self._require_https = require_https
        self._lock = threading.RLock()
        self._status = PlaybackStatus()
        self._process: subprocess.Popen[bytes] | None = None
        self._socket: socket.socket | None = None
        self._request_id = 0
        self._load_request: int | None = None
        # mpv numbers every loaded file. Events that belong to an earlier song
        # are ignored by comparing the wanted number with the started one.
        self._wanted_entry: int | None = None
        self._started_entry: int | None = None
        self._ready = False
        self._paused = False
        self._starved = False

    @property
    def status(self) -> PlaybackStatus:
        with self._lock:
            return self._status

    def play(self, url: str, *, title: str = "") -> None:
        """Start a URL from the beginning, replacing whatever was playing."""

        self._check_url(url)
        with self._lock:
            self._ensure_started()
            self._wanted_entry = self._started_entry = None
            self._ready = self._paused = self._starved = False
            self._status = PlaybackStatus(PlaybackState.LOADING)
            # Otherwise sound mixers show the whole download address.
            self._send("set_property", "force-media-title", title or "999")
            self._send("set_property", "pause", False)
            self._load_request = self._send("loadfile", url)
            status = self._status
        self._notify(status)

    def pause(self) -> None:
        self._set_paused(True)

    def resume(self) -> None:
        self._set_paused(False)

    def seek(self, seconds: float) -> None:
        with self._lock:
            if self._status.state in {PlaybackState.PLAYING, PlaybackState.PAUSED, PlaybackState.BUFFERING}:
                self._send("seek", max(0.0, float(seconds)), "absolute")

    def stop(self) -> None:
        """Stop the song but keep mpv ready for the next one."""

        with self._lock:
            if self._status.state is PlaybackState.IDLE:
                return
            self._wanted_entry = self._started_entry = self._load_request = None
            self._send("stop")
            self._status = PlaybackStatus()
            status = self._status
        self._notify(status)

    def close(self) -> None:
        """Stop playback and end the mpv process."""

        with self._lock:
            connection, process = self._socket, self._process
            self._socket = self._process = None
            self._wanted_entry = self._started_entry = self._load_request = None
            self._status = PlaybackStatus()
        _end(connection, process)

    def _check_url(self, url: str) -> None:
        parsed = urlparse(url)
        allowed = {"https"} if self._require_https else {"https", "http"}
        if parsed.scheme not in allowed or not parsed.netloc:
            raise ValueError("Only an HTTPS address can be played")

    def _set_paused(self, paused: bool) -> None:
        with self._lock:
            if self._status.state not in {
                PlaybackState.LOADING, PlaybackState.PLAYING, PlaybackState.PAUSED, PlaybackState.BUFFERING,
            }:
                return
            self._send("set_property", "pause", paused)

    def _ensure_started(self) -> None:
        if self._process is not None and self._process.poll() is None and self._socket is not None:
            return
        _end(self._socket, self._process)
        self._socket = self._process = None
        executable = shutil.which(self._executable)
        if executable is None:
            raise PlayerUnavailable(MPV_MISSING)
        ours, theirs = socket.socketpair()
        try:
            process = subprocess.Popen(
                [executable, *_OPTIONS, *self._extra_options, f"--input-ipc-client=fd://{theirs.fileno()}"],
                pass_fds=(theirs.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            ours.close()
            raise PlayerUnavailable(f"mpv could not be started: {exc}") from exc
        finally:
            theirs.close()
        self._socket, self._process = ours, process
        threading.Thread(target=self._read, args=(ours,), name="999-mpv", daemon=True).start()
        for number, name in enumerate(_OBSERVED, start=1):
            self._send("observe_property", number, name)

    def _send(self, *command: Any) -> int:
        self._request_id += 1
        if self._socket is not None:
            message = json.dumps({"command": command, "request_id": self._request_id}) + "\n"
            try:
                self._socket.sendall(message.encode("utf-8"))
            except OSError:
                pass  # the reader thread notices the closed connection and reports it
        return self._request_id

    def _read(self, connection: socket.socket) -> None:
        try:
            with connection.makefile("r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(message, dict):
                        self._handle(connection, message)
        except (OSError, ValueError):
            pass
        self._connection_lost(connection)

    def _connection_lost(self, connection: socket.socket) -> None:
        with self._lock:
            if connection is not self._socket:
                return  # closed on purpose
            process = self._process
            self._socket = self._process = None
            active = self._status.state not in {PlaybackState.IDLE, PlaybackState.ENDED, PlaybackState.FAILED}
            if active:
                self._status = replace(self._status, state=PlaybackState.FAILED, error=_PLAYER_STOPPED)
            status = self._status
        _end(connection, process)
        if active:
            self._notify(status)

    def _handle(self, connection: socket.socket, message: dict[str, Any]) -> None:
        with self._lock:
            if connection is not self._socket:
                return
            before = self._status
            self._apply(message)
            status = self._status
        if status != before:
            self._notify(status)

    def _apply(self, message: dict[str, Any]) -> None:
        event = message.get("event")
        if event is None:
            if message.get("request_id") == self._load_request and self._load_request is not None:
                self._load_request = None
                data = message.get("data")
                if message.get("error") != "success" or not isinstance(data, dict):
                    self._fail()
                else:
                    self._wanted_entry = data.get("playlist_entry_id")
            return
        if event == "start-file":
            self._started_entry = message.get("playlist_entry_id")
            return
        if event == "end-file":
            if self._wanted_entry is None or message.get("playlist_entry_id") != self._wanted_entry:
                return
            if message.get("reason") == "eof":
                duration = self._status.duration
                self._status = replace(
                    self._status,
                    state=PlaybackState.ENDED,
                    position=duration if duration is not None else self._status.position,
                )
                self._wanted_entry = None
            else:
                self._fail()
            return
        if self._wanted_entry is None or self._started_entry != self._wanted_entry:
            return
        if event == "playback-restart":
            self._ready = True
            self._update_state()
        elif event == "property-change":
            self._apply_property(message.get("name"), message.get("data"))

    def _apply_property(self, name: Any, value: Any) -> None:
        if name == "pause":
            self._paused = bool(value)
            self._update_state()
        elif name == "paused-for-cache":
            self._starved = bool(value)
            self._update_state()
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if name == "time-pos":
                self._status = replace(self._status, position=max(0.0, float(value)))
            elif name == "duration" and value > 0:
                self._status = replace(self._status, duration=float(value))
            elif name == "demuxer-cache-time":
                self._status = replace(self._status, buffered_until=float(value))

    def _update_state(self) -> None:
        if not self._ready:
            return
        if self._paused:
            state = PlaybackState.PAUSED
        elif self._starved:
            state = PlaybackState.BUFFERING
        else:
            state = PlaybackState.PLAYING
        self._status = replace(self._status, state=state)

    def _fail(self) -> None:
        self._status = replace(self._status, state=PlaybackState.FAILED, error=_LOAD_FAILED)
        self._wanted_entry = None

    def _notify(self, status: PlaybackStatus) -> None:
        listener = self.listener
        if listener is not None:
            listener(status)


def _end(connection: socket.socket | None, process: subprocess.Popen[bytes] | None) -> None:
    """Close the connection, which makes mpv quit, and make sure that it did."""

    if connection is not None:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        connection.close()
    if process is None:
        return
    for stop in (None, process.terminate, process.kill):
        if stop is not None:
            stop()
        try:
            process.wait(timeout=1)
            return
        except subprocess.TimeoutExpired:
            continue
