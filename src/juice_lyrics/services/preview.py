"""Listen to a catalogue song before acquiring it.

This holds the rules of the preview player and knows nothing about screens, so
the terminal and any later front end share it. It only streams: nothing is
written to the library, the queue or the disk.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum

from ..api.client import build_download_url
from ..config.settings import Settings
from ..library.matching import parse_length
from ..lyrics.timeline import LyricTimeline, site_timeline
from ..playback import AudioPlayer, MpvPlayer, PlaybackState, PlaybackStatus
from .catalogue import CatalogueSearchResult, SongDetails, SongId, get_song_details_by_id
from .session_media import SongSessionMedia, session_media_for_result

_END_MARGIN = 1.0
# Skipping quickly through songs should not ask the site for every one's lyrics.
_LYRICS_DELAY = 0.3


@dataclass(frozen=True, slots=True)
class PreviewTrack:
    song_id: SongId | None
    title: str
    era: str | None
    url: str
    length: float | None = None
    result: CatalogueSearchResult | None = field(default=None, compare=False, repr=False)

    def is_for(self, result: CatalogueSearchResult) -> bool:
        if self.song_id is not None or result.song_id is not None:
            return self.song_id == result.song_id
        return self.result == result


class LyricsState(str, Enum):
    LOADING = "loading"
    READY = "ready"
    NONE = "none"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PreviewSnapshot:
    """What a player bar needs to draw itself."""

    track: PreviewTrack | None = None
    playback: PlaybackStatus = PlaybackStatus()
    lyrics: LyricsState = LyricsState.LOADING
    # The line being sung; None before the first line.
    line: str | None = None


PlayerFactory = Callable[[], AudioPlayer]
SnapshotListener = Callable[[PreviewSnapshot], None]
LyricsLoader = Callable[[PreviewTrack], LyricTimeline]


def preview_track(settings: Settings, result: CatalogueSearchResult) -> PreviewTrack | None:
    """Describe a search result for playback, or None when it has no main audio."""

    if not result.downloadable or not result.media_path:
        return None
    return PreviewTrack(
        song_id=result.song_id,
        title=result.title or "Unknown title",
        era=result.era,
        url=build_download_url(settings.api_base, result.media_path),
        length=parse_length(result.length),
        result=result,
    )


def session_edit_track(
    settings: Settings,
    result: CatalogueSearchResult,
    *,
    media_lookup: Callable[[Settings, CatalogueSearchResult], SongSessionMedia] = session_media_for_result,
) -> PreviewTrack | None:
    """The song's session edit for playback, or None. This may ask the site."""

    edits = media_lookup(settings, result).edits
    if not edits:
        return None
    return PreviewTrack(
        song_id=result.song_id,
        title=f"{result.title or edits[0].stem} (session edit)",
        era=result.era,
        url=build_download_url(settings.api_base, edits[0].path),
        result=result,
    )


def load_timeline(
    settings: Settings,
    track: PreviewTrack,
    *,
    details_provider: Callable[..., SongDetails | None] = get_song_details_by_id,
) -> LyricTimeline:
    """Ask the site for the timed lyrics of a track."""

    if track.song_id is None:
        return LyricTimeline()
    details = details_provider(settings, track.song_id)
    return site_timeline(details.synced_lyrics if details else None, settings.word_lyrics)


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
        lyrics_loader: LyricsLoader | None = None,
        lyrics_delay: float = _LYRICS_DELAY,
    ) -> None:
        self.listener = listener
        self._player_factory = player_factory
        self._lyrics_loader = lyrics_loader
        self._lyrics_delay = lyrics_delay
        self._player: AudioPlayer | None = None
        self._lock = threading.RLock()
        self._track: PreviewTrack | None = None
        # Songs that can follow, in the order of the list the song came from.
        self._before: tuple[PreviewTrack, ...] = ()
        self._after: tuple[PreviewTrack, ...] = ()
        self._lyrics_state = LyricsState.NONE
        self._timeline = LyricTimeline()
        # Changes with every song, so late lyrics of an earlier one are dropped.
        self._lyrics_wanted = threading.Event()

    @property
    def snapshot(self) -> PreviewSnapshot:
        with self._lock:
            player = self._player
        return self._describe(player.status) if player is not None else PreviewSnapshot()

    def play(
        self,
        track: PreviewTrack,
        *,
        before: Sequence[PreviewTrack] = (),
        after: Sequence[PreviewTrack] = (),
    ) -> None:
        """Play a song from the start. Raises PlayerUnavailable without mpv.

        ``before`` and ``after`` are the songs around it in the list it came
        from, for :meth:`previous` and :meth:`next`.
        """

        with self._lock:
            if self._player is None:
                self._player = self._player_factory()
                self._player.listener = self._playback_changed
            player = self._player
            old = (self._track, self._before, self._after, self._lyrics_state, self._timeline)
            same_song = self._track == track and self._lyrics_state is not LyricsState.FAILED
            self._track, self._before, self._after = track, tuple(before), tuple(after)
            if not same_song:
                self._timeline = LyricTimeline()
                self._lyrics_state = LyricsState.LOADING if self._lyrics_loader else LyricsState.NONE
        try:
            player.play(track.url, title=track.title)
        except Exception:
            with self._lock:
                self._track, self._before, self._after, self._lyrics_state, self._timeline = old
            raise
        if not same_song:
            self._load_lyrics(track)

    def play_from(self, settings: Settings, results: Sequence[CatalogueSearchResult], index: int, track: PreviewTrack) -> None:
        """Play ``track``, the song at ``index`` of a result list.

        Next and previous then follow that list and skip songs without audio.
        """

        def playable(part: Sequence[CatalogueSearchResult]) -> tuple[PreviewTrack, ...]:
            return tuple(found for result in part if (found := preview_track(settings, result)) is not None)

        self.play(track, before=playable(results[:index]), after=playable(results[index + 1:]))

    def next(self) -> bool:
        """Play the next song of the list. False when there is none."""

        with self._lock:
            track, before, after = self._track, self._before, self._after
        if track is None or not after:
            return False
        self.play(after[0], before=(*before, track), after=after[1:])
        return True

    def previous(self) -> bool:
        """Play the previous song of the list. False when there is none."""

        with self._lock:
            track, before, after = self._track, self._before, self._after
        if track is None or not before:
            return False
        self.play(before[-1], before=before[:-1], after=(track, *after))
        return True

    def toggle(self) -> None:
        """Pause or resume; after the end or a failure, play the song again."""

        with self._lock:
            track, player, before, after = self._track, self._player, self._before, self._after
        if track is None or player is None:
            return
        state = player.status.state
        if state is PlaybackState.PAUSED:
            player.resume()
        elif state in {PlaybackState.PLAYING, PlaybackState.BUFFERING}:
            player.pause()
        elif state in {PlaybackState.ENDED, PlaybackState.FAILED}:
            self.play(track, before=before, after=after)

    def seek_to(self, seconds: float) -> None:
        current = self.snapshot
        with self._lock:
            player = self._player
        if current.track is None or player is None:
            return
        target = max(0.0, seconds)
        if current.playback.duration is not None:
            target = min(target, max(0.0, current.playback.duration - _END_MARGIN))
        player.seek(target)

    def seek_by(self, seconds: float) -> None:
        self.seek_to(self.snapshot.playback.position + seconds)

    def stop(self) -> None:
        """Stop and forget the song."""

        with self._lock:
            track, player = self._track, self._player
            self._forget()
        if track is None or player is None:
            return
        player.stop()
        self._notify(PreviewSnapshot())

    def close(self) -> None:
        """End the player for good. Call this when the app closes."""

        with self._lock:
            player = self._player
            self._player = None
            self._forget()
        if player is not None:
            player.listener = None
            player.close()

    def _forget(self) -> None:
        self._track = None
        self._before = self._after = ()
        self._timeline = LyricTimeline()
        self._lyrics_state = LyricsState.NONE
        self._lyrics_wanted.set()

    def _load_lyrics(self, track: PreviewTrack) -> None:
        loader = self._lyrics_loader
        if loader is None:
            return
        with self._lock:
            self._lyrics_wanted.set()
            cancelled = self._lyrics_wanted = threading.Event()

        def load() -> None:
            if cancelled.wait(self._lyrics_delay):
                return
            try:
                timeline = loader(track)
                state = LyricsState.READY if timeline.lines else LyricsState.NONE
            except Exception:  # lyrics are an extra; the song keeps playing
                timeline, state = LyricTimeline(), LyricsState.FAILED
            with self._lock:
                if cancelled.is_set():
                    return
                self._timeline, self._lyrics_state = timeline, state
            self._notify(self.snapshot)

        threading.Thread(target=load, name="999-preview-lyrics", daemon=True).start()

    def _playback_changed(self, status: PlaybackStatus) -> None:
        snapshot = self._describe(status)
        if snapshot.track is not None:
            self._notify(snapshot)

    def _describe(self, status: PlaybackStatus) -> PreviewSnapshot:
        with self._lock:
            track, lyrics, timeline = self._track, self._lyrics_state, self._timeline
        if track is None:
            return PreviewSnapshot()
        # Until the file answers, show the length that the catalogue gives.
        if status.duration is None and track.length is not None:
            status = replace(status, duration=track.length)
        return PreviewSnapshot(track, status, lyrics, timeline.line_at(status.position))

    def _notify(self, snapshot: PreviewSnapshot) -> None:
        listener = self.listener
        if listener is not None:
            listener(snapshot)
