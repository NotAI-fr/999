"""Settings that can be changed right here. The file has the rest."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Container, VerticalScroll
from textual.events import Click, Key, Resize
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Static
from textual.worker import Worker, WorkerState

from ...services.settings_snapshot import SettingsSnapshot, SettingsSource
from ..dialogs import MenuDialog, SongInfoDialog
from ..player_bar import fit
from ..row_list import RowList
from .base import HubScreen, Keys

Saver = Callable[[str, object], None]


@dataclass(frozen=True, slots=True)
class Option:
    key: str
    label: str
    about: str
    # Every value with its name. Two make a switch, none is a folder.
    values: tuple[tuple[object, str], ...] = ()
    # Whether 999 only reads it when it starts.
    at_start: bool = False


_ON_OFF = ((True, "On"), (False, "Off"))
GROUPS: tuple[tuple[str, tuple[Option, ...]], ...] = (
    ("Downloads", (
        Option("music_dir", "Music folder", "New songs are saved here, and Library shows what is in it."),
        Option("start_downloads", "Start downloads at once",
               "When this is off, songs wait in Downloads until you start them.", _ON_OFF),
        Option("ask_above_mb", "Ask before downloads over", "For a whole selection together.",
               ((100, "100 MB"), (250, "250 MB"), (500, "500 MB"), (1000, "1 GB"), (0, "Never ask"))),
    )),
    ("Lyrics", (
        Option("check_lyrics", "Look for corrected lyrics", "When 999 starts. It only looks; you decide what is updated.",
               (("daily", "Once a day"), ("weekly", "Once a week"), ("never", "Only when I ask"))),
        Option("word_lyrics", "Word for word timing", "Most music players cannot show this, so it is off by default.",
               (("word", "On"), ("line", "Off"))),
    )),
    ("Look", (
        Option("colors", "Colours", "Changes the next time you open 999.",
               (("terminal", "Follow my terminal"), ("dark", "999 dark"), ("light", "999 light")), at_start=True),
        Option("icons", "Icons", "Choose plain when you see boxes instead of icons. Changes the next time you open 999.",
               (("nerd", "Nerd Font"), ("plain", "Plain")), at_start=True),
    )),
)
OPTIONS = tuple(option for _, options in GROUPS for option in options)


class FolderDialog(ModalScreen[Path | None]):
    """Ask for a folder that exists."""

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self._folder = folder

    def compose(self) -> ComposeResult:
        with Container(id="folder-dialog"):
            yield Static("Music folder", id="dialog-title", markup=False)
            yield Input(short_path(self._folder), id="folder-path")
            yield Static("Your songs stay where they are. 999 only looks in the new folder.", id="folder-note", markup=False)
            yield Static("Enter Save   Esc Cancel", id="menu-help", markup=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        folder = Path(event.value.strip()).expanduser()
        if not event.value.strip() or not folder.is_absolute():
            problem = "Type the whole path, such as ~/Music."
        elif not folder.is_dir():
            problem = "There is no folder with this name."
        else:
            self.dismiss(folder)
            return
        note = self.query_one("#folder-note", Static)
        note.update(problem)
        note.add_class("-error")

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            event.prevent_default()
            event.stop()
            self.dismiss(None)


class SettingsScreen(HubScreen):
    def __init__(self, settings: Any, *, snapshot_provider: Callable[[Any], SettingsSnapshot], saver: Saver) -> None:
        super().__init__("settings", "Settings")
        self.settings = settings
        self._snapshot_provider = snapshot_provider
        self._saver = saver
        # What was chosen for options that only count from the next start.
        self._chosen: dict[str, object] = {}
        self.selected_index = 0
        self._advanced_worker: Worker[SettingsSnapshot] | None = None

    def compose_content(self) -> Iterable[Widget]:
        with VerticalScroll(id="settings-scroll", can_focus=False):
            for name, _ in GROUPS:
                yield Static(name, classes="settings-heading", markup=False)
                with Container(classes="settings-group"):
                    yield RowList(id=f"settings-{name.lower()}")
        yield Static("", id="settings-about", markup=False)

    def on_mount(self) -> None:
        super().on_mount()
        self.refresh_snapshot()

    def refresh_snapshot(self) -> None:
        first = 0
        for name, options in GROUPS:
            rows = self.query_one(f"#settings-{name.lower()}", RowList)
            rows.show(len(options), lambda row, first=first: self._row(first + row))
            first += len(options)
        self._show_choice()

    def keys(self) -> Keys:
        return (("Enter", "Change"), ("m", "Advanced and more"), ("Esc", "Back"))

    def more_options(self) -> Sequence[tuple[str, str, Callable[[], None]]]:
        return (("d", "Advanced: site address, timeouts and file paths", self._open_advanced),)

    @property
    def selected(self) -> Option:
        return OPTIONS[self.selected_index]

    def _value(self, option: Option) -> object:
        return self._chosen.get(option.key, getattr(self.settings, option.key))

    def _row(self, index: int) -> Text:
        option = OPTIONS[index]
        value = self._value(option)
        if option.values:
            name = next((name for known, name in option.values if known == value), "")
            # A number from the file that is not in the list.
            name = name or (f"{value} MB" if option.key == "ask_above_mb" else str(value))
        else:
            name = short_path(Path(str(value)))
        width = self.query(RowList).first().size.width
        label = fit(option.label, min(cell_len(option.label), max(10, width // 2)))
        room = max(4, width - cell_len(label) - 2)
        if cell_len(name) > room:  # The end of a path says the most.
            name = "…" + name[-(room - 1):]
        text = Text(label + " " * max(2, width - cell_len(label) - cell_len(name)), no_wrap=True)
        return text.append(name, self.app.theme_variables["ink" if index == self.selected_index else "faint"])

    def _show_choice(self) -> None:
        first = 0
        for name, options in GROUPS:
            rows = self.query_one(f"#settings-{name.lower()}", RowList)
            inside = first <= self.selected_index < first + len(options)
            rows.selected = self.selected_index - first if inside else None
            if inside:
                self.call_after_refresh(
                    self.query_one("#settings-scroll", VerticalScroll).scroll_to_widget, rows, animate=False
                )
            first += len(options)
        self._about(self.selected.about)

    def _about(self, message: str, *, bad: bool = False) -> None:
        about = self.query_one("#settings-about", Static)
        about.update(message)
        about.set_class(bad, "-error")

    def _select(self, index: int) -> None:
        self.selected_index = max(0, min(len(OPTIONS) - 1, index))
        self._show_choice()

    def on_key(self, event: Key) -> None:
        moves = {
            "down": self.selected_index + 1, "j": self.selected_index + 1,
            "up": self.selected_index - 1, "k": self.selected_index - 1,
            "home": 0, "end": len(OPTIONS) - 1,
        }
        if event.key in moves:
            self._select(moves[event.key])
        elif event.key in {"enter", "space"}:
            self._change()
        elif event.key == "escape":
            self.app.action_back()
        else:
            return
        event.prevent_default()
        event.stop()

    def on_click(self, event: Click) -> None:
        first = 0
        for name, options in GROUPS:
            if event.widget is self.query_one(f"#settings-{name.lower()}", RowList) and event.y < len(options):
                again = first + event.y == self.selected_index
                self._select(first + event.y)
                if again:
                    self._change()
                return
            first += len(options)

    # -- changing ----------------------------------------------------------------

    def _change(self) -> None:
        option = self.selected
        if not option.values:
            if problem := self.app.why_folder_must_stay():
                self._about(problem, bad=True)
                return
            self.app.push_screen(
                FolderDialog(Path(self.settings.music_dir)),
                lambda folder: self._save(option, folder) if folder is not None else None,
            )
        elif len(option.values) == 2:
            first, second = (value for value, _ in option.values)
            self._save(option, second if self._value(option) == first else first)
        else:
            options = [(str(number), name) for number, (_, name) in enumerate(option.values, start=1)]
            now = next((at for at, (value, _) in enumerate(option.values) if value == self._value(option)), 0)
            self.app.push_screen(
                MenuDialog(option.label, options, chosen=now),
                lambda key: self._save(option, option.values[int(key) - 1][0]) if key is not None else None,
            )

    def _save(self, option: Option, value: object) -> None:
        if value == self._value(option):
            return
        try:
            self._saver(option.key, value)
        except (OSError, RuntimeError, ValueError) as exc:
            self._about(str(exc), bad=True)
            return
        if option.at_start:
            self._chosen[option.key] = value
        else:
            setattr(self.settings, option.key, value)
            self.app.setting_changed(option.key)
        self.refresh_snapshot()

    # -- the rest ------------------------------------------------------------------

    def _open_advanced(self) -> None:
        self._advanced_worker = self.run_worker(
            lambda: self._snapshot_provider(self.settings),
            thread=True, exclusive=True, group="settings-advanced", exit_on_error=False,
        )

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._advanced_worker or not self.app.is_running:
            return
        if event.state is WorkerState.SUCCESS and self.app.screen is self:
            self.app.push_screen(SongInfoDialog("Advanced", advanced_fields(event.worker.result)))
        elif event.state is WorkerState.ERROR:
            self._about(f"The settings could not be read: {event.worker.error}", bad=True)

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self.refresh_snapshot()


_UNITS = {
    "timeout": " seconds", "delay": " seconds", "duration_tolerance": " seconds", "cache_ttl_hours": " hours",
}


# The labels of the CLI, in fewer words.
_SHORT = {
    "api_base": "Site", "timeout": "Give up after", "delay": "Pause", "duration_tolerance": "Length slack",
    "cache_ttl_hours": "Keep answers", "cache": "Cache", "state": "Known songs", "jobs": "Downloads",
    "lyrics_dir": "Old lyrics_dir",
}


def advanced_fields(snapshot: SettingsSnapshot) -> list[tuple[str, str | None]]:
    """What only the config file can change, and where 999 keeps its files."""

    shown = {option.key for option in OPTIONS}
    fields: list[tuple[str, str | None]] = [
        ("Version", snapshot.application_version),
        ("Config file", short_path(snapshot.config_path)),
    ]
    for item in snapshot.values:
        if item.key not in shown and item.key != "external_lyrics":
            note = " (default)" if item.source is SettingsSource.DEFAULT else ""
            fields.append((_SHORT.get(item.key, item.label), f"{item.value}{_UNITS.get(item.key, '')}{note}"))
    for path in snapshot.paths:
        if path.key not in {"music", "config"}:
            missing = "" if path.exists else " (not there yet)"
            fields.append((_SHORT.get(path.key, path.label), f"{short_path(path.path)}{missing}"))
    fields.append(("rmpc", snapshot.rmpc.detail))
    if snapshot.warnings:
        fields.append(("Problems", " ".join(snapshot.warnings)))
    return fields


def short_path(path: Path) -> str:
    try:
        return f"~/{Path(path).relative_to(Path.home())}"
    except ValueError:
        return str(path)
