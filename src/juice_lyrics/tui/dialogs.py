"""The small windows every section shares."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Generic, TypeVar

from textual.app import ComposeResult
from textual.containers import Container, Grid
from textual.events import Click, Key
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Static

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
        for action, label in self._labels.items():
            self.query_one(f"#dialog-{action}", DialogAction).update(f"[{label}]" if action == choice else label)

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
    """Pick one thing from a short list. Returns its key, or None."""

    def __init__(self, title: str, options: Sequence[tuple[str, str]], *, note: str = "") -> None:
        super().__init__()
        self._heading = title
        self._options = tuple(options)
        self._note = note
        self.index = 0

    def compose(self) -> ComposeResult:
        with Container(id="dialog"):
            yield Static(self._heading, id="dialog-title", markup=False)
            if self._note:
                yield Static(self._note, id="dialog-body", markup=False)
            yield Static("", id="menu-options", markup=False)
            yield Static("↑/↓ Choose · Enter Open · Esc Close", id="menu-help", markup=False)

    def on_mount(self) -> None:
        self._show_options()

    def _show_options(self) -> None:
        self.query_one("#menu-options", Static).update(
            "\n".join(
                f"{'>' if position == self.index else ' '} {label}  ({key})"
                for position, (key, label) in enumerate(self._options)
            )
        )

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "q"}:
            self.dismiss(None)
        elif event.key in {"down", "j"}:
            self.index = min(len(self._options) - 1, self.index + 1)
            self._show_options()
        elif event.key in {"up", "k"}:
            self.index = max(0, self.index - 1)
            self._show_options()
        elif event.key == "enter":
            self.dismiss(self._options[self.index][0])
        elif event.key in {key for key, _ in self._options}:
            self.dismiss(event.key)
        else:
            return
        event.prevent_default()
        event.stop()
