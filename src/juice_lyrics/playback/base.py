"""What every audio player offers, so a front end never depends on one program."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class PlayerUnavailable(RuntimeError):
    """The program that plays audio is missing or cannot be started."""


class PlaybackState(str, Enum):
    IDLE = "idle"
    LOADING = "loading"
    PLAYING = "playing"
    PAUSED = "paused"
    BUFFERING = "buffering"
    ENDED = "ended"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PlaybackStatus:
    """One moment of playback. Times are seconds."""

    state: PlaybackState = PlaybackState.IDLE
    position: float = 0.0
    duration: float | None = None
    buffered_until: float | None = None
    error: str | None = None


StatusListener = Callable[[PlaybackStatus], None]


class AudioPlayer(Protocol):
    """Plays one URL at a time.

    The listener runs on a background thread. Front ends must hand the status
    over to their own thread before touching widgets.
    """

    listener: StatusListener | None

    @property
    def status(self) -> PlaybackStatus: ...

    def play(self, url: str, *, title: str = "") -> None: ...

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def seek(self, seconds: float) -> None: ...

    def stop(self) -> None: ...

    def close(self) -> None: ...
