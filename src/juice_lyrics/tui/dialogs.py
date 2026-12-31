"""The small windows every section shares."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Generic, TypeVar

from textual.app import ComposeResult
from textual.containers import Container, Grid, VerticalScroll
from textual.events import Click, Key
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Static

from .row_list import RowList
from .song_info import Fields, fields_table

Answer = TypeVar("Answer")

# Section keys do nothing while a window is open.
_SECTION_KEYS = frozenset("12345")


class DialogAction(Static):
    can_focus = True

    class Activated(Message):
        def __init__(self, action: str) -> None:
            self.action = action
            super().__init__()

    def __init__(self, label: str, action: str, *, id: str) -> None:
        super().__init__(label, id=id, markup=False)
        self.action = action

    def on_click(self, event: Click) -> None:
        self.post_message(self.Activated(self.action))


class ConfirmDialog(ModalScreen[Answer | None], Generic[Answer]):
    """Ask before something that is hard to undo.

    Cancel is chosen first, so Enter alone changes nothing. Confirming returns
    ``answer``; anything else returns None.
    """

    def __init__(
        self,
        title: str,
        body: str,
        *,
        confirm: str,
        answer: Answer,
        cancel: str = "Cancel",
        can_confirm: bool = True,
    ) -> None:
        super().__init__()
        self._heading = title
        self._body = body
        self._labels = {"confirm": confirm, "cancel": cancel}
        self._answer = answer
        self._can_confirm = can_confirm
        self._choice = "cancel"
        self._answered = False

    def compose(self) -> ComposeResult:
        with Container(id="dialog"):
            yield Static(self._heading, id="dialog-title", markup=False)
            yield Static(self._body, id="dialog-body", markup=False)
            with Grid(id="dialog-actions"):
                for action, label in self._labels.items():
                    yield DialogAction(label, action, id=f"dialog-{action}")

    def on_mount(self) -> None:
        self.query_one("#dialog-confirm", DialogAction).disabled = not self._can_confirm
        self._choose("cancel")
        self.call_after_refresh(self.query_one("#dialog-cancel", DialogAction).focus)

    def _choose(self, choice: str) -> None:
        self._choice = choice
        for action in self._labels:
            self.query_one(f"#dialog-{action}", DialogAction).set_class(action == choice, "-chosen")

    def on_dialog_action_activated(self, event: DialogAction.Activated) -> None:
        self._finish(event.action)

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "n"}:
            self._finish("cancel")
        elif event.key == "y":
            self._finish("confirm")
        elif event.key == "enter":
            self._finish(self._choice)
        elif event.key in {"left", "right", "tab", "shift+tab"}:
            if self._can_confirm and not self._answered:
                self._choose("confirm" if self._choice == "cancel" else "cancel")
                self.query_one(f"#dialog-{self._choice}", DialogAction).focus()
        elif event.key not in _SECTION_KEYS and not self._answered:
            return
        event.prevent_default()
        event.stop()

    def _finish(self, choice: str) -> None:
        if self._answered or (choice == "confirm" and not self._can_confirm):
            return
        self._answered = True
        self.dismiss(self._answer if choice == "confirm" else None)


class MenuDialog(ModalScreen[str | None]):
    """Pick one thing from a short list. Returns its key, or None.

    Every option has a letter that chooses it directly.
    """

    def __init__(self, title: str, options: Sequence[tuple[str, str]], *, note: str = "", chosen: int = 0) -> None:
        super().__init__()
        self._heading = title
        self._options = tuple(options)
        self._note = note
        self.index = chosen

    def compose(self) -> ComposeResult:
        with Container(id="dialog"):
            yield Static(self._heading, id="dialog-title", markup=False)
            if self._note:
                yield Static(self._note, id="dialog-body", markup=False)
            yield RowList(id="menu-options")
            yield Static("↑↓ Choose   Enter Open   Esc Close", id="menu-help", markup=False)

    def on_mount(self) -> None:
        rows = self.query_one("#menu-options", RowList)
        width = max(len(label) for _, label in self._options) + 3
        rows.show_lines([f"{label:{width}}{key}" for key, label in self._options])
        rows.selected = self.index

    @property
    def chosen(self) -> str:
        """The label of the highlighted option."""

        return self._options[self.index][1]

    def _choose(self, index: int) -> None:
        self.index = index % len(self._options)
        self.query_one("#menu-options", RowList).selected = self.index

    def on_click(self, event: Click) -> None:
        rows = self.query_one("#menu-options", RowList)
        if event.widget is rows and event.y < len(self._options):
            self.dismiss(self._options[event.y][0])
        elif event.widget is self:
            self.dismiss(None)

    def on_key(self, event: Key) -> None:
        if event.key in {key for key, _ in self._options}:
            self.dismiss(event.key)
        elif event.key in {"escape", "q", "m"}:
            self.dismiss(None)
        elif event.key in {"down", "j"}:
            self._choose(self.index + 1)
        elif event.key in {"up", "k"}:
            self._choose(self.index - 1)
        elif event.key == "enter":
            self.dismiss(self._options[self.index][0])
        elif event.key not in _SECTION_KEYS:
            return
        event.prevent_default()
        event.stop()


class SongInfoDialog(ModalScreen[None]):
    """Everything known about one song."""

    def __init__(self, title: str, fields: Sequence[tuple[str, str | None]]) -> None:
        super().__init__()
        self._heading = title
        self._fields = fields

    def compose(self) -> ComposeResult:
        with Container(id="song-info"):
            yield Static(self._heading, id="dialog-title", markup=False)
            with VerticalScroll(id="song-info-scroll"):
                yield Static(id="song-info-fields", markup=False)
            yield Static("↑↓ Scroll   Esc Close", id="menu-help", markup=False)

    def on_mount(self) -> None:
        self.query_one("#song-info-scroll", VerticalScroll).focus()
        self.show(self._fields)

    def show(self, fields: Fields) -> None:
        """Show other fields, for what arrives while the window is open."""

        self._fields = fields
        for shown in self.query("#song-info-fields").results(Static):
            shown.update(fields_table(fields, self.app.theme_variables["faint"]))

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "enter", "q", "i"}:
            self.dismiss(None)
        elif event.key not in _SECTION_KEYS:
            return
        event.prevent_default()
        event.stop()


class LyricsDialog(ModalScreen[None]):
    """The lyrics of one song. They may arrive while the window is open."""

    def __init__(self, title: str, text: str) -> None:
        super().__init__()
        self._heading = title
        self._text = text

    def compose(self) -> ComposeResult:
        with Container(id="lyrics-window"):
            yield Static(self._heading, id="dialog-title", markup=False)
            with VerticalScroll(id="lyrics-window-scroll"):
                yield Static(self._text, id="lyrics-window-text", markup=False)
            yield Static("↑↓ Scroll   Esc Close", id="menu-help", markup=False)

    def on_mount(self) -> None:
        self.query_one("#lyrics-window-scroll", VerticalScroll).focus()
        # The lyrics can arrive between composing and mounting.
        self.show(self._text)

    def show(self, text: str) -> None:
        self._text = text
        for shown in self.query("#lyrics-window-text").results(Static):
            shown.update(text)

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "enter", "q", "y"}:
            self.dismiss(None)
        elif event.key not in _SECTION_KEYS:
            return
        event.prevent_default()
        event.stop()
