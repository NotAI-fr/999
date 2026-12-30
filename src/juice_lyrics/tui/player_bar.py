"""The two-line preview player that stays at the bottom of every section."""

from __future__ import annotations

from dataclasses import dataclass

from rich.cells import cell_len, set_cell_size
from rich.text import Text
from textual.events import Click, Resize
from textual.message import Message
from textual.widgets import Static

from ..playback import PlaybackState
from ..services.preview import LyricsState, PreviewSnapshot

_NARROW = 90
_ICONS = {
    PlaybackState.LOADING: "◌",
    PlaybackState.BUFFERING: "◌",
    PlaybackState.PLAYING: "▶",
    PlaybackState.PAUSED: "‖",
    PlaybackState.ENDED: "■",
    PlaybackState.FAILED: "!",
}


@dataclass(frozen=True, slots=True)
class BarLayout:
    """The drawn bar and where its clickable parts are, in cells."""

    text: Text
    timeline: tuple[int, int]
    buttons: tuple[tuple[int, int, str], ...]


def format_time(seconds: float | None) -> str:
    if seconds is None:
        return "?:??"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}:{rest:02d}"


def _message(snapshot: PreviewSnapshot) -> tuple[str, str]:
    playback = snapshot.playback
    if playback.state is PlaybackState.LOADING:
        return "Loading…", "dim"
    if playback.state is PlaybackState.BUFFERING:
        return "Waiting for the site…", "dim"
    if playback.state is PlaybackState.ENDED:
        return "Finished. P plays it again, > plays the next result", "dim"
    if playback.state is PlaybackState.FAILED:
        return f"{playback.error or 'Could not play this song.'} P tries again", "red"
    if snapshot.lyrics is LyricsState.LOADING:
        return "Loading lyrics…", "dim"
    if snapshot.lyrics is LyricsState.FAILED:
        return "The lyrics could not be loaded", "dim"
    if snapshot.lyrics is LyricsState.NONE:
        return "No timed lyrics for this song", "dim"
    return f"♪ {snapshot.line or '…'}", ""


def draw_bar(snapshot: PreviewSnapshot, width: int, *, queued: bool = False) -> BarLayout:
    track, playback = snapshot.track, snapshot.playback
    text = Text(no_wrap=True, overflow="crop")
    if track is None or width < 20:
        return BarLayout(text, (0, 0), ())
    narrow = width < _NARROW

    # First line: state, title, position, time line, length.
    title_width = min(24, width // 3) if narrow else 36
    title = track.title if narrow or not track.era else f"{track.title} · {track.era}"
    if cell_len(title) > title_width:
        title = set_cell_size(title, title_width - 1) + "…"
    position, duration = playback.position, playback.duration
    before = f" {format_time(position):>5} "
    after = f" {format_time(duration)}"
    text.append(_ICONS.get(playback.state, " ") + " ", style="bold blue")
    text.append(set_cell_size(title, title_width), style="bold")
    text.append(before)
    start = 2 + title_width + len(before)
    length = max(1, width - start - len(after))
    played = loaded = 0
    if duration:
        played = min(length - 1, int(length * position / duration))
        loaded = min(length, int(length * (playback.buffered_until or 0) / duration))
    text.append("━" * played + "●", style="blue")
    ahead = max(0, loaded - played - 1)
    text.append("━" * ahead + "─" * (length - played - 1 - ahead), style="dim")
    text.append(after + "\n")

    # Second line: a message on the left, the buttons on the right.
    pausable = playback.state in {PlaybackState.PLAYING, PlaybackState.BUFFERING, PlaybackState.LOADING}
    labels = (
        ("P" if narrow else "P Pause" if pausable else "P Play", "toggle"),
        ("<" if narrow else "< Prev", "previous"),
        (">" if narrow else "> Next", "next"),
        (("✓" if queued else "+") if narrow else "+ Queued" if queued else "+ Queue", "queue"),
        ("X" if narrow else "X Close", "stop"),
    )
    buttons_width = sum(len(label) + 2 for label, _ in labels) + len(labels) - 1
    message, style = _message(snapshot)
    room = max(0, width - 2 - buttons_width - 1)
    if cell_len(message) > room:
        message = set_cell_size(message, max(0, room - 1)) + "…"
    text.append("  ")
    text.append(set_cell_size(message, room), style=style)
    text.append(" ")
    column = 2 + room + 1
    buttons = []
    for number, (label, action) in enumerate(labels):
        if number:
            text.append(" ")
            column += 1
        shown = f"[{label}]"
        text.append(shown, style="blue")
        buttons.append((column, column + len(shown), action))
        column += len(shown)
    return BarLayout(text, (start, start + length), tuple(buttons))


class PlayerBar(Static):
    """Draws the shared preview player. It is hidden until a song is played."""

    can_focus = False

    class Pressed(Message):
        def __init__(self, action: str) -> None:
            self.action = action
            super().__init__()

    class Jumped(Message):
        def __init__(self, seconds: float) -> None:
            self.seconds = seconds
            super().__init__()

    def __init__(self) -> None:
        super().__init__("", id="player-bar", markup=False)
        self.display = False
        self._snapshot = PreviewSnapshot()
        self._queued = False
        self._layout_parts: BarLayout | None = None

    def show(self, snapshot: PreviewSnapshot, *, queued: bool = False) -> None:
        self._snapshot = snapshot
        self._queued = queued
        self.display = snapshot.track is not None
        self._draw()

    def on_resize(self, event: Resize) -> None:
        self._draw()

    def _draw(self) -> None:
        width = self.content_size.width
        if self._snapshot.track is None or not width:
            return
        layout = draw_bar(self._snapshot, width, queued=self._queued)
        # The position changes many times a second, the picture far less often.
        if self._layout_parts is None or layout.text != self._layout_parts.text:
            self.update(layout.text)
        self._layout_parts = layout

    def on_click(self, event: Click) -> None:
        layout, offset = self._layout_parts, event.get_content_offset(self)
        if layout is None or offset is None:
            return
        if offset.y == 0:
            start, end = layout.timeline
            duration = self._snapshot.playback.duration
            if duration and start <= offset.x < end:
                self.post_message(self.Jumped(duration * (offset.x - start) / max(1, end - start)))
        elif offset.y == 1:
            for start, end, action in layout.buttons:
                if start <= offset.x < end:
                    self.post_message(self.Pressed(action))
