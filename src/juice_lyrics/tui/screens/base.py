from __future__ import annotations

from collections.abc import Iterable, Sequence

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Container, Horizontal
from textual.events import Click, Resize, ScreenResume
from textual.message import Message
from textual.screen import Screen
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

    def show(self, keys: Keys) -> None:
        self._keys = keys
        self._draw()

    def on_resize(self, event: Resize) -> None:
        self._draw()

    def _draw(self) -> None:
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

    def compose_content(self) -> Iterable[Widget]:
        return ()

    def keys(self) -> Keys:
        """The key line of this section."""

        return (("m", "More"),)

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
        """Say in the corner how far the downloads are, wherever the user is."""

        runner = getattr(self.app, "download_runner", None)
        if runner is None or not self.is_mounted:
            return
        activity = runner.activity
        note = ""
        if activity.running:
            note = f"Downloading {max(1, activity.position)} of {max(1, activity.total)}"
        for widget in self.query("#download-note").results(Static):
            if getattr(self, "_download_note", "") != note:
                self._download_note = note
                widget.update(note)

    def on_screen_resume(self, event: ScreenResume) -> None:
        self.set_focus(None)
        self.show_player()
        self.show_downloading()

    def on_resize(self, event: Resize) -> None:
        self.set_class(event.size.width < 70, "-narrow")
        self.set_class(event.size.height < 30, "-short")
