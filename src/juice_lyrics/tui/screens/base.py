from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Container, Horizontal
from textual.events import Click, Resize, ScreenResume
from textual.message import Message
from textual.screen import Screen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Static

from ..player_bar import PlayerBar

_SECTIONS = (
    ("dashboard", "1 Home"),
    ("browse", "2 Browse"),
    ("library", "3 Library"),
    ("downloads", "4 Downloads"),
)

Keys = Sequence[tuple[str, str]]


class NavigationItem(Static):
    """Lightweight mouse navigation without themed button state styling."""

    can_focus = False

    class Activated(Message):
        def __init__(self, item: NavigationItem) -> None:
            self.item = item
            super().__init__()

    def __init__(self, label: str, section: str) -> None:
        super().__init__(label, id=f"nav-{section}", markup=False)
        self.section = section

    def on_click(self, event: Click) -> None:
        self.post_message(self.Activated(self))


class KeyLine(Static):
    """The keys that matter here, on one line. ``? Help`` has the rest."""

    def __init__(self) -> None:
        super().__init__("", id="key-line")
        self._keys: Keys = ()
        self._message = ""
        self._bad = False

    def show(self, keys: Keys) -> None:
        self._keys = keys
        self._draw()

    def say(self, message: str, *, bad: bool = False) -> None:
        """Show a message instead of the keys, until it is cleared with ""."""

        self._message, self._bad = message, bad
        self._draw()

    def on_resize(self, event: Resize) -> None:
        self._draw()

    def _draw(self) -> None:
        if self._message:
            color = self.app.theme_variables["bad" if self._bad else "ink"]
            self.update(Text(self._message, color, no_wrap=True, overflow="ellipsis"))
            return
        faint = self.app.theme_variables["faint"]
        help_key = ("?", "Help")
        shown: list[tuple[str, str]] = []
        room = self.size.width - len(" ".join(help_key))
        for key, label in self._keys:
            room -= len(key) + len(label) + 4
            if room < 0:
                break
            shown.append((key, label))
        text = Text(no_wrap=True)
        for key, label in (*shown, help_key):
            if text:
                text.append("   ")
            text.append(key, "bold").append(f" {label}", faint)
        self.update(text)


class HubScreen(Screen[None]):
    """The frame around every section: tabs, player and key line."""

    # Keys work straight away: nothing takes them until a field is chosen.
    AUTO_FOCUS = ""

    def __init__(self, section: str, title: str) -> None:
        super().__init__(id=f"screen-{section}")
        self.section = section
        self.title = title
        self._message = ""
        self._message_timer: Timer | None = None

    def compose_content(self) -> Iterable[Widget]:
        return ()

    def keys(self) -> Keys:
        """The key line of this section."""

        return (("m", "More"),)

    def more_options(self) -> Sequence[tuple[str, str, Callable[[], None]]]:
        """What this section adds to the More menu: letter, name and action."""

        return ()

    def compose(self) -> ComposeResult:
        sections = _SECTIONS
        if self.section not in dict(_SECTIONS):
            sections = (*_SECTIONS, (self.section, self.title or ""))
        with Horizontal(id="top-line"):
            yield Static("999", id="brand")
            for section, label in sections:
                item = NavigationItem(label, section)
                item.set_class(section == self.section, "-current")
                yield item
            yield Static("", id="download-note", markup=False)
        with Container(id="screen-content"):
            yield from self.compose_content()
        yield PlayerBar()
        yield KeyLine()

    def on_mount(self) -> None:
        self.show_keys()

    def show_keys(self) -> None:
        self.query_one(KeyLine).show(self.keys())

    def show_player(self) -> None:
        """Draw the app's preview player as it is right now."""

        preview = getattr(self.app, "preview", None)
        if preview is not None and self.is_mounted:
            for bar in self.query(PlayerBar):
                bar.show(preview.snapshot)

    def show_downloading(self) -> None:
        """Say in the top line how far the downloads are, wherever the user is."""

        runner = getattr(self.app, "download_runner", None)
        if runner is None or not self.is_mounted or self._message:
            return
        activity = runner.activity
        note = ""
        if activity.running:
            note = f"{max(1, activity.position)} of {max(1, activity.total)}"
            if self.size.width >= 80:  # Below that the tabs leave no room for the word.
                note = f"Downloading {note}"
        for widget in self.query("#download-note").results(Static):
            if getattr(self, "_download_note", "") != note:
                self._download_note = note
                widget.update(note)

    def say(self, message: str, *, bad: bool = False, seconds: float = 4) -> None:
        """Show a short message in the top line, or in the key line when it is long."""

        self._clear_message()
        note = self.query_one("#download-note", Static)
        self._message = message
        if cell_len(message) <= note.size.width:
            self._download_note = message
            note.update(Text(message, self.app.theme_variables["bad" if bad else "ink"]))
        else:
            self.query_one(KeyLine).say(message, bad=bad)
        self._message_timer = self.set_timer(seconds, self._clear_message)

    def _clear_message(self) -> None:
        if self._message_timer is not None:
            self._message_timer.stop()
            self._message_timer = None
        self._message = ""
        self.query_one(KeyLine).say("")
        self.show_downloading()

    def on_screen_resume(self, event: ScreenResume) -> None:
        self.set_focus(None)
        self.show_player()
        self.show_downloading()

    def on_resize(self, event: Resize) -> None:
        self.set_class(event.size.width < 70, "-narrow")
        self.set_class(event.size.height < 30, "-short")
        self.show_downloading()
