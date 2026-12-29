"""Listen to a catalogue song before acquiring it.

This holds the rules of the preview player and knows nothing about screens, so
the terminal and any later front end share it. It only streams: nothing is
written to the library, the queue or the disk.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..api.client import build_download_url
from ..config.settings import Settings
from ..library.matching import parse_length
from ..playback import AudioPlayer, MpvPlayer, PlaybackState, PlaybackStatus
from .catalogue import CatalogueSearchResult, SongId

PlayerFactory = Callable[[], AudioPlayer]
_END_MARGIN = 1.0


@dataclass(frozen=True, slots=True)
class PreviewTrack:
    song_id: SongId | None
    title: str
    era: str | None
    url: str
    length: float | None = None


@dataclass(frozen=True, slots=True)
class PreviewSnapshot:
    """What a player bar needs to draw itself."""

    track: PreviewTrack | None = None
    playback: PlaybackStatus = PlaybackStatus()


SnapshotListener = Callable[[PreviewSnapshot], None]


def preview_track(settings: Settings, result: CatalogueSearchResult) -> PreviewTrack | None:
    """Describe a search result for playback, or None when it has no audio."""

    if not result.downloadable or not result.media_path:
        return None
    return PreviewTrack(
        song_id=result.song_id,
        title=result.title or "Unknown title",
        era=result.era,
        url=build_download_url(settings.api_base, result.media_path),
        length=parse_length(result.length),
    )


class PreviewPlayer:
    """The one preview player of a running app.

    ``listener`` is called from a background thread as well as from the
    caller's thread; front ends must hand snapshots over to their own thread.
    """

    def __init__(
        self,
        listener: SnapshotListener | None = None,
        *,
        player_factory: PlayerFactory = MpvPlayer,
    ) -> None:
        self.listener = listener
        self._player_factory = player_factory
        self._player: AudioPlayer | None = None
        self._lock = threading.RLock()
        self._track: PreviewTrack | None = None

    @property
    def snapshot(self) -> PreviewSnapshot:
        with self._lock:
            track, player = self._track, self._player
        if track is None or player is None:
            return PreviewSnapshot()
        return self._describe(track, player.status)

    def play(self, track: PreviewTrack) -> None:
        """Play a song from the start. Raises PlayerUnavailable without mpv."""

        with self._lock:
            if self._player is None:
                self._player = self._player_factory()
                self._player.listener = self._playback_changed
            player, previous = self._player, self._track
            self._track = track
        try:
            player.play(track.url, title=track.title)
        except Exception:
            with self._lock:
                self._track = previous
            raise

    def toggle(self) -> None:
        """Pause or resume; after the end or a failure, play the song again."""

        with self._lock:
            track, player = self._track, self._player
        if track is None or player is None:
            return
        state = player.status.state
        if state is PlaybackState.PAUSED:
            player.resume()
        elif state in {PlaybackState.PLAYING, PlaybackState.BUFFERING}:
            player.pause()
        elif state in {PlaybackState.ENDED, PlaybackState.FAILED}:
            self.play(track)

    def seek_to(self, seconds: float) -> None:
        current = self.snapshot
        if current.track is None or self._player is None:
            return
        target = max(0.0, seconds)
        if current.playback.duration is not None:
            target = min(target, max(0.0, current.playback.duration - _END_MARGIN))
        self._player.seek(target)

    def seek_by(self, seconds: float) -> None:
        self.seek_to(self.snapshot.playback.position + seconds)

    def stop(self) -> None:
        """Stop and forget the song."""

        with self._lock:
            track, player = self._track, self._player
            self._track = None
        if track is None or player is None:
            return
        player.stop()
        self._notify(PreviewSnapshot())

    def close(self) -> None:
        """End the player for good. Call this when the app closes."""

        with self._lock:
            player = self._player
            self._player = self._track = None
        if player is not None:
            player.listener = None
            player.close()

    def _playback_changed(self, status: PlaybackStatus) -> None:
        with self._lock:
            track = self._track
        if track is not None:
            self._notify(self._describe(track, status))

    @staticmethod
    def _describe(track: PreviewTrack, status: PlaybackStatus) -> PreviewSnapshot:
        # Until the file answers, show the length that the catalogue gives.
        if status.duration is None and track.length is not None:
            status = replace(status, duration=track.length)
        return PreviewSnapshot(track, status)

    def _notify(self, snapshot: PreviewSnapshot) -> None:
        listener = self.listener
        if listener is not None:
            listener(snapshot)
