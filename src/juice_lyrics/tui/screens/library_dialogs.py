"""The windows that open over Library."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from rich.text import Text
from textual import work
from textual.containers import Container, Horizontal, VerticalScroll
from textual.events import Key, Resize
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Static
from textual.worker import Worker, WorkerState

from ...backup.manager import BackupRecord
from ...services.catalogue import CataloguePage, CatalogueSearchResult
from ...services.download_queue import (
    QueueAddResult,
    QueueBatchAddResult,
    add_batch_to_download_queue,
    plan_queue_batch_additions,
)
from ...services.library_status import LibrarySnapshot, LibraryTrack
from ...services.library_sync import LibrarySyncPlan, MatchOutcome
from ...services.missing_library import CatalogueCoverage, MissingLibraryReport, get_missing_library
from ...services.queue_additions import was_added
from ...services.settings_snapshot import IntegrationStatus, SettingsSnapshot
from ...services.session_media import format_size
from ..dialogs import ConfirmDialog, MenuDialog
from ..player_bar import fit
from ..row_list import RowList
from ..song_info import basic_fields, fields_table, main_fields
from .new_lyrics import own_warning

ManualSearchProvider = Callable[..., CataloguePage]
MissingLibraryProvider = Callable[..., MissingLibraryReport]
QueuePlanProvider = Callable[..., QueueAddResult | QueueBatchAddResult]
QueueAddProvider = Callable[..., QueueAddResult | QueueBatchAddResult]
_SECTION_KEYS = frozenset("12345")


@dataclass(frozen=True, slots=True)
class ManualMatchChoice:
    song_id: Any
    api_name: str


class ListDialog(ModalScreen[Any]):
    """A window around one list: moving, scrolling and redrawing."""

    # The list has the keys until a field is chosen.
    AUTO_FOCUS = ""
    LIST = ""
    SCROLL = ""

    def __init__(self) -> None:
        super().__init__()
        self.index = 0

    def on_resize(self, event: Resize) -> None:
        # The same sizes as in the sections, so the window covers what is under it.
        self.set_class(event.size.width < 70, "-narrow")
        self.set_class(event.size.height < 30, "-short")

    def rows(self) -> int:
        """How many rows can be chosen."""

        raise NotImplementedError

    def row(self, index: int) -> str | Text:
        raise NotImplementedError

    def chosen_changed(self) -> None:
        """Another row is selected."""

    def show_rows(self) -> None:
        rows = self.query_one(self.LIST, RowList)
        self.index = max(0, min(self.index, self.rows() - 1))
        rows.show(self.rows(), self.row)
        rows.selected = self.index if self.rows() else None
        self._scroll_to_row()
        self.chosen_changed()

    def show_message(self, message: str) -> None:
        self.query_one(self.LIST, RowList).show_message(message)

    def select(self, index: int) -> None:
        if not self.rows():
            return
        self.index = max(0, min(self.rows() - 1, index))
        self.query_one(self.LIST, RowList).selected = self.index
        self._scroll_to_row()
        self.chosen_changed()

    def _scroll_to_row(self) -> None:
        self.query_one(self.SCROLL, VerticalScroll).scroll_to_region(
            Region(0, self.index, 1, 1), animate=False, immediate=True, x_axis=False,
        )

    def move(self, key: str) -> bool:
        """Handle the keys that move in the list."""

        page = max(1, self.query_one(self.SCROLL, VerticalScroll).size.height - 1)
        steps = {
            "down": self.index + 1, "j": self.index + 1, "up": self.index - 1, "k": self.index - 1,
            "pagedown": self.index + page, "pageup": self.index - page, "home": 0, "end": self.rows() - 1,
        }
        if key not in steps:
            return False
        self.select(steps[key])
        return True


class DialogInput(Input):
    """A search field in a window. Esc and the down key go to the list."""

    def on_key(self, event: Key) -> None:
        if event.key == "question_mark":
            self.app.action_show_help()
        elif event.key in {"escape", "down"}:
            self.screen.set_focus(None)
        else:
            return
        event.prevent_default()
        event.stop()


class ManualMatchDialog(ListDialog):
    """Choose which song a file is. Only 999's own notes change."""

    LIST = "#manual-match-results"
    SCROLL = "#manual-match-scroll"

    def __init__(self, settings: Any, track: LibraryTrack, search_provider: ManualSearchProvider) -> None:
        super().__init__()
        self.settings = settings
        self.track = track
        self._search_provider = search_provider
        self.results: tuple[CatalogueSearchResult, ...] = ()
        self._search_worker: Worker[tuple[CataloguePage | None, str | None]] | None = None

    def compose(self) -> Iterable[Widget]:
        now = f"\nNow: {self.track.matched_title}" if self.track.matched_title else ""
        length = f" · {track_length(self.track)}" if self.track.duration_seconds else ""
        with Container(id="manual-match-dialog", classes="list-dialog"):
            yield Static("Which song is this?", id="dialog-title")
            yield Static(f"{self.track.filename}{length}{now}", id="manual-match-context", markup=False)
            yield DialogInput(value=self.track.title, placeholder="Search the site", id="manual-match-query")
            with VerticalScroll(id=self.SCROLL[1:], can_focus=False):
                yield RowList("Searching…", id=self.LIST[1:])
            yield Static("Enter Choose   / Search   Esc Cancel", id="menu-help", markup=False)

    def on_mount(self) -> None:
        self._start_search(self.track.title)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if query := event.value.strip():
            self.set_focus(None)
            self._start_search(query)

    def _start_search(self, query: str) -> None:
        self.results = ()
        self.index = 0
        self.show_message("Searching…")
        self._search_worker = self._search(query)

    @work(thread=True, exclusive=True, group="manual-match-search", exit_on_error=False)
    def _search(self, query: str) -> tuple[CataloguePage | None, str | None]:
        try:
            return self._search_provider(self.settings, query, page=1, page_size=50, refresh=False), None
        except Exception as exc:
            return None, str(exc) or type(exc).__name__

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._search_worker or event.state is not WorkerState.SUCCESS:
            return
        page, error = event.worker.result
        if page is None:
            self.show_message(f"The site could not be searched: {error}")
            return
        self.results = tuple(song for song in page.results if song.song_id is not None and song.title)
        if self.results:
            self.show_rows()
        else:
            self.show_message("No songs found. Press / to search for another name.")

    def rows(self) -> int:
        return len(self.results)

    def row(self, index: int) -> Text:
        song = self.results[index]
        faint = self.app.theme_variables["ink" if index == self.index else "faint"]
        width = max(16, self.query_one(self.LIST, RowList).size.width - 30)
        return Text().append(fit(song.title or "", width - 1) + " ").append(
            f"{fit(song.era or '', 7)} {fit(song.category or '', 15)} {song.length or '':5}", faint
        )

    def on_key(self, event: Key) -> None:
        if isinstance(self.app.focused, Input):
            return
        if event.key == "escape":
            self.dismiss(None)
        elif event.key == "slash":
            self.set_focus(self.query_one("#manual-match-query", Input))
        elif event.key == "enter" and self.results:
            song = self.results[self.index]
            self.dismiss(ManualMatchChoice(song.song_id, song.title or ""))
        elif not self.move(event.key) and event.key not in _SECTION_KEYS:
            return
        event.prevent_default()
        event.stop()


class MissingLibraryDialog(ListDialog):
    """Songs on the site that are not in the music folder, by their ID only."""

    LIST = "#missing-library-list"
    SCROLL = "#missing-library-list-scroll"

    def __init__(
        self,
        settings: Any,
        snapshot: LibrarySnapshot,
        *,
        report_provider: MissingLibraryProvider = get_missing_library,
        queue_plan_provider: QueuePlanProvider = plan_queue_batch_additions,
        queue_add_provider: QueueAddProvider = add_batch_to_download_queue,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.snapshot = snapshot
        self._report_provider = report_provider
        self._queue_plan_provider = queue_plan_provider
        self._queue_add_provider = queue_add_provider
        self.report: MissingLibraryReport | None = None
        self.results: tuple[CatalogueSearchResult, ...] = ()
        self._load_worker: Worker[MissingLibraryReport] | None = None
        self._queue_worker: Worker[QueueAddResult | QueueBatchAddResult] | None = None

    def compose(self) -> Iterable[Widget]:
        with Container(id="missing-library-dialog", classes="list-dialog"):
            yield Static("Songs you don't have", id="dialog-title")
            yield Static("Comparing your library with the site…", id="missing-library-summary", markup=False)
            yield DialogInput(placeholder="Search these songs", id="missing-library-query")
            with Horizontal(id="missing-library-main"):
                with VerticalScroll(id=self.SCROLL[1:], can_focus=False):
                    yield RowList(id=self.LIST[1:])
                with VerticalScroll(id="missing-library-detail-scroll", can_focus=False):
                    yield Static("", id="missing-library-detail", markup=False)
            yield Static("a Download   / Search   Esc Close", id="menu-help", markup=False)

    def on_mount(self) -> None:
        self._load_worker = self._load_report()

    @work(thread=True, exclusive=True, group="missing-library-load", exit_on_error=False)
    def _load_report(self) -> MissingLibraryReport:
        return self._report_provider(self.settings, self.snapshot)

    @work(thread=True, group="missing-library-queue", exit_on_error=False)
    def _queue_selected(self, song: CatalogueSearchResult) -> QueueAddResult | QueueBatchAddResult:
        planned = self._queue_plan_provider(self.settings, (song,))
        plan = getattr(planned, "plan", None)
        return planned if plan is None else self._queue_add_provider(plan)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is self._load_worker:
            if event.state is WorkerState.SUCCESS:
                self.report = event.worker.result
                self._say(self._summary(self.report))
                self._filter()
            elif event.state is WorkerState.ERROR:
                self._say("The site could not be read. Try again later.")
        elif event.worker is self._queue_worker:
            if event.state is WorkerState.SUCCESS:
                self._queue_worker = None
                self._say(event.worker.result.message)
                if was_added(event.worker.result):
                    self.app.start_downloads(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._queue_worker = None
                self._say("This song could not be added to Downloads.")

    def _say(self, message: str) -> None:
        self.query_one("#missing-library-summary", Static).update(message)

    @staticmethod
    def _summary(report: MissingLibraryReport) -> str:
        if report.coverage is CatalogueCoverage.UNAVAILABLE:
            return "The site could not be read. Try again later."
        parts = [_files(report.missing_count)]
        if report.local_unknown_count:
            # Only certain matches count as yours.
            verb = "is" if report.local_unknown_count == 1 else "are"
            parts.append(f"{report.local_unknown_count} of your files {verb} not recognised and may be in this list")
        if not report.complete:
            parts.append("only a part of the site could be read")
        return " · ".join(parts)

    def on_input_changed(self, event: Input.Changed) -> None:
        self._filter()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.set_focus(None)

    def _filter(self) -> None:
        if self.report is None:
            return
        query = self.query_one("#missing-library-query", Input).value.strip().casefold()
        self.results = tuple(
            song for song in self.report.recordings
            if not query or query in " ".join(
                filter(None, (song.title, song.category, song.era, song.album, *song.artists))
            ).casefold()
        )
        if self.results:
            self.show_rows()
            return
        self.query_one("#missing-library-detail", Static).update("")
        if self.report.recordings:
            self.show_message("No songs found.")
        elif self.report.complete:
            self.show_message("You have every song that is on the site.")
        else:
            self.show_message("Nothing to show.")

    def rows(self) -> int:
        return len(self.results)

    def row(self, index: int) -> Text:
        song = self.results[index]
        faint = self.app.theme_variables["ink" if index == self.index else "faint"]
        width = max(12, self.query_one(self.LIST, RowList).size.width - 8)
        return Text().append(fit(song.title or "Untitled", width - 1) + " ").append(song.era or "", faint)

    def chosen_changed(self) -> None:
        if self.results:
            song = self.results[self.index]
            fields = [*basic_fields(song), *main_fields(song)]
            if not song.downloadable:
                fields.append(("Audio", "Not on the site"))
            self.query_one("#missing-library-detail", Static).update(
                fields_table(fields, self.app.theme_variables["faint"])
            )

    def on_key(self, event: Key) -> None:
        if isinstance(self.app.focused, Input):
            return
        if event.key == "escape":
            self.dismiss(None)
        elif event.key == "question_mark":
            self.app.action_show_help()
        elif event.key == "slash":
            self.set_focus(self.query_one("#missing-library-query", Input))
        elif event.key == "a" and self.results and self._queue_worker is None:
            song = self.results[self.index]
            if song.downloadable:
                self._say("Adding to Downloads…")
                self._queue_worker = self._queue_selected(song)
            else:
                self._say("The site has no audio for this song.")
        elif not self.move(event.key) and event.key not in _SECTION_KEYS:
            return
        event.prevent_default()
        event.stop()


class BackupBrowser(ListDialog):
    """Pick an older version of the files. Nothing changes here yet."""

    LIST = "#backup-list"
    SCROLL = "#backup-scroll"

    def __init__(self, records: Sequence[BackupRecord]) -> None:
        super().__init__()
        # Counting reads the backup folders, so do it once.
        self.records = tuple(reversed(records))
        self._labels = [
            f"{record.created_at.astimezone():%Y-%m-%d %H:%M}   {_files(record.file_count):<10}   {_kind(record)}"
            for record in self.records
        ]

    def compose(self) -> Iterable[Widget]:
        with Container(id="dialog"):
            yield Static("Backups", id="dialog-title")
            yield Static(
                "999 saves your lyrics here before it changes them. Which ones do you want back?"
                if self.records else "There are no backups yet. 999 makes one before it changes lyrics.",
                id="dialog-body", markup=False,
            )
            with VerticalScroll(id=self.SCROLL[1:], can_focus=False):
                yield RowList(id=self.LIST[1:])
            yield Static("Enter Choose   x Delete   Esc Close" if self.records else "Esc Close", id="menu-help", markup=False)

    def on_mount(self) -> None:
        self.show_rows()

    def rows(self) -> int:
        return len(self.records)

    def row(self, index: int) -> str:
        return self._labels[index]

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            self.dismiss(None)
        elif event.key == "enter" and self.records:
            self.dismiss(("restore", (self.records[self.index],)))
        elif event.key == "x" and self.records:
            self._ask_which()
        elif not self.move(event.key) and event.key not in _SECTION_KEYS:
            return
        event.prevent_default()
        event.stop()

    def _ask_which(self) -> None:
        one = (self.records[self.index],)
        full = tuple(record for record in self.records if record.full_copies)
        if len(full) < 2:
            self.dismiss(("delete", one))
            return

        def chosen(key: str | None) -> None:
            if key is not None:
                self.dismiss(("delete", one if key == "o" else full))

        self.app.push_screen(MenuDialog("Delete backups", [
            ("o", "Only this one"),
            ("f", f"All {len(full)} with full copies, {format_size(sum(record.size for record in full))}"),
        ]), chosen)


class DeleteBackupsDialog(ConfirmDialog[tuple[BackupRecord, ...]]):
    def __init__(self, records: tuple[BackupRecord, ...]) -> None:
        what = "this backup" if len(records) == 1 else f"{len(records)} backups"
        super().__init__(
            f"Delete {what}?",
            f"This frees {format_size(sum(record.size for record in records))}. Your music folder does not change, "
            "but you can no longer go back to these files.",
            confirm="Delete",
            answer=records,
        )


class RestoreDialog(ConfirmDialog[BackupRecord]):
    """Confirm replacing the current files with a backup."""

    def __init__(self, record: BackupRecord) -> None:
        super().__init__(
            "Go back to this backup?",
            (
                f"This replaces {_files(record.file_count)}{lrc_note(record)} with the copies from "
                f"{record.created_at.astimezone():%Y-%m-%d %H:%M}. Tags you edited and songs you cut since then go back too."
            ) if record.full_copies else (
                f"This puts back the lyrics of {_files(record.file_count)} from "
                f"{record.created_at.astimezone():%Y-%m-%d %H:%M}. Tags stay as they are, and songs you cut or moved "
                "since then are left alone."
            ),
            confirm="Go back",
            answer=record,
        )


class MaintenanceDialog(ConfirmDialog[LibrarySyncPlan]):
    """Confirm new lyrics that were found for one song or for all."""

    def __init__(self, plan: LibrarySyncPlan) -> None:
        count = plan.ready_files
        songs = f"{count} song{'s' if count != 1 else ''}"
        found = [
            f"{number} {label}" for number, label in (
                (plan.synced_files, "with timing"), (plan.plain_files, "without timing"),
            ) if number
        ]
        missed = [
            f"{number} {label}" for number, label in (
                (plan.unresolved_files, "not recognised"),
                (plan.no_lyrics_files, "without lyrics on the site"),
                (plan.analysis_failures, "could not be checked"),
                (plan.own_files, "with your own lyrics"),
            ) if number
        ]
        body = f"The site has lyrics for {songs}: {', '.join(found)}."
        if missed:
            body += f"\nSkipped: {', '.join(missed)}."
        super().__init__(
            f"Update the lyrics of {songs}?",
            f"{body}\n\nYour files are backed up first."
            + own_warning([track for track in plan.tracks if track.outcome is MatchOutcome.MATCHED]),
            confirm="Update",
            answer=plan,
            can_confirm=bool(count),
        )


class RmpcDialog(ConfirmDialog[SettingsSnapshot]):
    """Show the rmpc check, and offer the setup when it would help."""

    def __init__(self, snapshot: SettingsSnapshot) -> None:
        rmpc = snapshot.rmpc
        body = rmpc.detail
        not_configured = rmpc.status is IntegrationStatus.DETECTED_NOT_CONFIGURED
        if not_configured and rmpc.config_exists:
            body += "\n\nSet up rmpc? This may update its configuration."
        elif not_configured:
            body += "\n\nOpen rmpc once to create its configuration, then check again."
        super().__init__(
            "Lyrics in rmpc",
            body,
            confirm="Set up rmpc",
            cancel="Close",
            answer=snapshot,
            can_confirm=not_configured and rmpc.config_exists,
        )


def _kind(record: BackupRecord) -> str:
    if not record.full_copies:
        return "Lyrics"
    return f"Full cop{'y' if record.file_count == 1 else 'ies'}, {format_size(record.size)}"


def lrc_note(record: BackupRecord) -> str:
    count = record.lrc_count
    return f" and {count} .lrc file{'s' if count != 1 else ''}" if count else ""


def track_length(track: LibraryTrack) -> str:
    if track.duration_seconds is None:
        return ""
    minutes, seconds = divmod(max(0, round(track.duration_seconds)), 60)
    return f"{minutes}:{seconds:02d}"


def _files(count: int) -> str:
    return f"{count:,} song{'s' if count != 1 else ''}"
