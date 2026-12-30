"""The two-line preview player that stays at the bottom of every section."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from rich.cells import cell_len, set_cell_size
from rich.text import Text
from textual.events import Click, Resize
from textual.message import Message
from textual.widgets import Static

from ..playback import PlaybackState
from ..services.preview import LyricsState, PreviewSnapshot
from .palette import DARK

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
    """What the second line says, and its colour."""

    playback = snapshot.playback
    if playback.state is PlaybackState.LOADING:
        return "Loading…", "faint"
    if playback.state is PlaybackState.BUFFERING:
        return "Waiting for the site…", "faint"
    if playback.state is PlaybackState.ENDED:
        return "Finished", "faint"
    if playback.state is PlaybackState.FAILED:
        return playback.error or "Could not play this song.", "bad"
    if snapshot.lyrics is LyricsState.LOADING:
        return "Loading lyrics…", "faint"
    if snapshot.lyrics is LyricsState.FAILED:
        return "The lyrics could not be loaded", "faint"
    if snapshot.lyrics is LyricsState.NONE:
        return "No timed lyrics for this song", "faint"
    return snapshot.line or "♪", "ink"


def fit(text: str, width: int) -> str:
    """``text`` in exactly ``width`` cells, with … when it does not fit."""

    if width <= 0:
        return ""
    return set_cell_size(text, width) if cell_len(text) <= width else set_cell_size(text, width - 1) + "…"


def draw_bar(snapshot: PreviewSnapshot, width: int, colors: Mapping[str, str] = DARK) -> BarLayout:
    track, playback = snapshot.track, snapshot.playback
    text = Text(no_wrap=True, overflow="crop")
    if track is None or width < 20:
        return BarLayout(text, (0, 0), ())

    # First line: title, state, position, time line, length.
    title_width = min(34, width // 3)
    title = fit(track.title, min(cell_len(track.title), title_width - 2))
    text.append(title, style="bold")
    text.append(f" {_ICONS.get(playback.state, ' ')}", style=colors["tint"])
    text.append(" " * (title_width - 2 - cell_len(title)))
    position, duration = playback.position, playback.duration
    before = f" {format_time(position):>5}  "
    after = f"  {format_time(duration)}"
    text.append(before, style=colors["faint"])
    start = title_width + len(before)
    length = max(1, width - start - len(after))
    played = min(length, int(length * position / duration)) if duration else 0
    text.append("━" * played, style=colors["tint"])
    text.append("━" * (length - played), style=colors["picked"])
    text.append(after + "\n", style=colors["faint"])

    # Second line: the lyric or a message on the left, the keys on the right.
    state = playback.state
    pausable = state in {PlaybackState.PLAYING, PlaybackState.BUFFERING, PlaybackState.LOADING}
    toggle = "p Pause" if pausable else "p Play again" if state is PlaybackState.ENDED else (
        "p Try again" if state is PlaybackState.FAILED else "p Play"
    )
    labels = [(toggle, "toggle"), ("← ", "back"), ("→ Skip   ", "forward"), ("Esc Close", "stop")]
    if width < 50:
        labels = [("p", "toggle"), ("← ", "back"), ("→", "forward")]
    keys_width = sum(len(label) for label, _ in labels) + 3
    message, color = _message(snapshot)
    room = max(0, width - keys_width - 2)
    text.append(fit(message, room), style=colors[color])
    text.append("  ")
    column = width - keys_width
    buttons = []
    for label, action in labels:
        text.append(label, style=colors["faint"])
        buttons.append((column, column + len(label), action))
        column += len(label)
        if action == "toggle":
            text.append("   ")
            column += 3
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
        self._layout_parts: BarLayout | None = None

    def show(self, snapshot: PreviewSnapshot) -> None:
        self._snapshot = snapshot
        self.display = snapshot.track is not None
        self._draw()

    def on_resize(self, event: Resize) -> None:
        self._draw()

    def _draw(self) -> None:
        width = self.content_size.width
        if self._snapshot.track is None or not width:
            return
        layout = draw_bar(self._snapshot, width, self.app.theme_variables)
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
