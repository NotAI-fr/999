from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import work
from textual.binding import Binding
from textual.containers import Container, Grid, Vertical, VerticalScroll
from textual.events import Click, Key, Resize, ScreenResume
from textual.geometry import Region
from textual.message import Message
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Select, Static
from textual.worker import Worker, WorkerState

from ...services.library_status import (
    LibraryLrcStatus,
    LibraryLyricStatus,
    LibraryMatchStatus,
    LibrarySnapshot,
    LibraryStateStatus,
    LibraryTrack,
)
from ...services.hash_cache import forget_hashes
from ...services.library_identity import IdentityBackfillResult
from ...services.library_index_sync import LibraryIndexSyncResult
from ...services.lyrics_search import (
    LyricsSearchIndex,
    LyricsSearchResult,
    build_lyrics_search_index,
)
from .lyrics_updates import LyricsUpdatesDialog
from ...services.missing_library import (
    CatalogueCoverage,
    MissingLibraryReport,
    get_missing_library,
)
from ...services.download_queue import (
    QueueAddResult,
    QueueBatchAddResult,
    add_batch_to_download_queue,
    plan_queue_batch_additions,
)
from ...services.catalogue import (
    CataloguePage,
    CatalogueSearchResult,
    SongDetails,
    get_song_details_by_id,
)
from ...services.manual_identity import (
    ManualIdentityResult,
    set_manual_identity,
)
from ...services.library_sync import LibrarySyncPlan, MatchOutcome, SyncLyricType
from ...services.library_sync import LibrarySyncResult, SyncEvent, SyncEventKind
from ...backup.manager import BackupRecord
from ...services.settings_snapshot import IntegrationStatus, SettingsSnapshot
from .base import HubScreen

SnapshotProvider = Callable[[Any], LibrarySnapshot]
IdentityProvider = Callable[..., IdentityBackfillResult]
IndexSyncProvider = Callable[..., LibraryIndexSyncResult]
LyricsSearchProvider = Callable[..., LyricsSearchIndex]
ManualSearchProvider = Callable[..., CataloguePage]
ManualIdentityProvider = Callable[..., ManualIdentityResult]
MissingLibraryProvider = Callable[..., MissingLibraryReport]
QueuePlanProvider = Callable[..., QueueAddResult | QueueBatchAddResult]
QueueAddProvider = Callable[..., QueueAddResult | QueueBatchAddResult]
CatalogueDetailsProvider = Callable[..., SongDetails | None]
PreviewProvider = Callable[[Any], LibrarySyncPlan]
ExecutionProvider = Callable[..., LibrarySyncResult]
BackupProvider = Callable[[], tuple[BackupRecord, ...]]
RestoreProvider = Callable[[Path, Path], int]
RmpcStatusProvider = Callable[[Any], SettingsSnapshot]
RmpcSetupProvider = Callable[[Path, Path], Path]


class LibraryFilter(str, Enum):
    ALL = "all"
    MATCHED = "matched"
    UNMATCHED = "unmatched"
    SYNCED = "synced"
    PLAIN = "plain"
    NO_LYRICS = "no_lyrics"
    ATTENTION = "attention"


_FILTER_OPTIONS = (
    ("All", LibraryFilter.ALL.value),
    ("Matched", LibraryFilter.MATCHED.value),
    ("Unmatched", LibraryFilter.UNMATCHED.value),
    ("Synced lyrics", LibraryFilter.SYNCED.value),
    ("Plain lyrics", LibraryFilter.PLAIN.value),
    ("No lyrics", LibraryFilter.NO_LYRICS.value),
    ("Lyrics to improve", LibraryFilter.ATTENTION.value),
)


class LibraryInput(Input):
    """Local search input that preserves global section shortcuts."""

    def on_key(self, event: Key) -> None:
        if not self.value and event.key in {"f", "x"}:
            action = {
                "f": self.screen._open_lyrics_search,
                "x": self.screen._open_more,
            }[event.key]
            action()
            event.prevent_default()
            event.stop()
            return
        if event.key == "escape":
            self.screen.set_focus(None)
            event.prevent_default()
            event.stop()
            return
        if event.key == "question_mark":
            self.app.action_show_help()
            event.prevent_default()
            event.stop()
            return
        if event.key == "slash":
            self.screen.action_focus_search()
            event.prevent_default()
            event.stop()
            return


class LyricsSearchInput(Input):
    """Query entry that keeps result navigation available while typing."""

    def on_key(self, event: Key) -> None:
        dialog = self.screen
        if not isinstance(dialog, LyricsSearchDialog):
            return
        if event.key == "escape":
            dialog.dismiss(None)
        elif event.key == "down":
            dialog.move_selection(1)
        elif event.key == "up":
            dialog.move_selection(-1)
        elif event.key == "enter":
            dialog.select_result()
        else:
            return
        event.prevent_default()
        event.stop()


class LibrarySelect(Select[str]):
    """Local status selector that preserves global section shortcuts."""

    def on_key(self, event: Key) -> None:
        if not self.expanded and event.key in {"f", "x"}:
            action = {
                "f": self.screen._open_lyrics_search,
                "x": self.screen._open_more,
            }[event.key]
            action()
            event.prevent_default()
            event.stop()
            return
        if event.key == "question_mark":
            self.app.action_show_help()
            event.prevent_default()
            event.stop()
            return
        if event.key == "slash":
            self.screen.action_focus_search()
            event.prevent_default()
            event.stop()
            return
        if event.key in "12345":
            sections = ("dashboard", "browse", "library", "downloads", "settings")
            self.app.action_show_section(sections[int(event.key) - 1])
            event.prevent_default()
            event.stop()


@dataclass(frozen=True, slots=True)
class SnapshotOutcome:
    snapshot: LibrarySnapshot | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class IdentityOutcome:
    result: IdentityBackfillResult | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class PreviewOutcome:
    plan: LibrarySyncPlan | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    result: LibrarySyncResult | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class BackupOutcome:
    records: tuple[BackupRecord, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ManualMatchChoice:
    song_id: Any
    api_name: str


@dataclass(frozen=True, slots=True)
class ManualIdentityOutcome:
    result: ManualIdentityResult | None = None
    error: str | None = None
    action: str = "match"


class LibraryDialogAction(Static):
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


class LyricsSearchDialog(ModalScreen[str | None]):
    """Offline, incrementally indexed lyric phrase search."""

    def __init__(
        self,
        settings: Any,
        snapshot: LibrarySnapshot,
        *,
        index_provider: LyricsSearchProvider = build_lyrics_search_index,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.snapshot = snapshot
        self._index_provider = index_provider
        self.index: LyricsSearchIndex | None = None
        self.results: tuple[LyricsSearchResult, ...] = ()
        self.selected_index = 0
        self._worker: Worker[LyricsSearchIndex] | None = None

    def compose(self) -> Iterable[Widget]:
        with Container(id="lyrics-search-dialog"):
            yield Static("Search Lyrics", id="lyrics-search-title")
            yield Static("Building local lyrics index…", id="lyrics-search-status", markup=False)
            yield LyricsSearchInput(
                placeholder="Type remembered words or a phrase",
                id="lyrics-search-query",
            )
            with Grid(id="lyrics-search-main"):
                with VerticalScroll(id="lyrics-search-results-scroll"):
                    yield Static("Indexing local lyrics…", id="lyrics-search-results", markup=False)
                with VerticalScroll(id="lyrics-search-detail-scroll"):
                    yield Static("Matches stay entirely on this device.", id="lyrics-search-detail", markup=False)
            yield Static(
                "Type to search · ↑/↓ navigate · Enter open track · Esc return",
                id="lyrics-search-help",
                markup=False,
            )

    def on_mount(self) -> None:
        self.query_one("#lyrics-search-query", Input).focus()
        self._worker = self._build_index()

    @work(thread=True, exclusive=True, group="lyrics-search-index", exit_on_error=False)
    def _build_index(self) -> LyricsSearchIndex:
        return self._index_provider(self.settings, self.snapshot)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._worker:
            return
        if event.state is WorkerState.SUCCESS:
            self.index = event.worker.result
            index = self.index
            message = (
                f"Ready · {len(index.entries)} tracks · {index.indexed_count} indexed · "
                f"{index.reused_count} reused"
            )
            if index.removed_count:
                message += f" · {index.removed_count} removed"
            if index.rebuilt:
                message += " · cache rebuilt"
            if index.persistence_warning:
                message += " · cache could not be saved"
            self.query_one("#lyrics-search-status", Static).update(message)
            self._update_results()
        elif event.state is WorkerState.ERROR:
            self.query_one("#lyrics-search-status", Static).update(
                "Lyrics index could not be loaded. No files were changed."
            )
            self.query_one("#lyrics-search-results", Static).update("Search unavailable.")

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "lyrics-search-query":
            self._update_results()

    def _update_results(self) -> None:
        query = self.query_one("#lyrics-search-query", Input).value
        self.results = self.index.search(query) if self.index is not None else ()
        self.selected_index = 0
        self._render_results()

    def _render_results(self) -> None:
        query = self.query_one("#lyrics-search-query", Input).value.strip()
        listing = self.query_one("#lyrics-search-results", Static)
        detail = self.query_one("#lyrics-search-detail", Static)
        if self.index is None:
            return
        if not query:
            listing.update("Type words from a lyric to search your local library.")
            detail.update("Case, ordinary punctuation, and repeated whitespace are ignored.")
            return
        if not self.results:
            listing.update("No local lyric matches.")
            detail.update("Try a shorter exact phrase.")
            return
        lines = []
        for index, result in enumerate(self.results):
            marker = ">" if index == self.selected_index else " "
            timestamp = _lyrics_timestamp(result.timestamp_ms)
            count = f" · {result.hit_count} hits" if result.hit_count > 1 else ""
            lines.append(
                f"{marker} {result.title[:28]:28} · {timestamp:5} · “{result.matching_line}”{count}"
            )
        listing.update(Text("\n".join(lines), no_wrap=True, overflow="ellipsis"))
        selected = self.results[self.selected_index]
        context = []
        if selected.context_before:
            context.append(f"  {selected.context_before}")
        context.append(f"> {_lyrics_timestamp(selected.timestamp_ms)}  {selected.matching_line}")
        if selected.context_after:
            context.append(f"  {selected.context_after}")
        detail.update(
            "\n".join(
                [
                    selected.title,
                    str(selected.path),
                    f"Source: {'adjacent LRC' if selected.source == 'lrc' else 'embedded lyrics'}",
                    f"Matches in track: {selected.hit_count}",
                    "",
                    *context,
                ]
            )
        )

    def move_selection(self, amount: int) -> None:
        if not self.results:
            return
        self.selected_index = max(0, min(len(self.results) - 1, self.selected_index + amount))
        self._render_results()

    def select_result(self) -> None:
        if self.results:
            self.dismiss(self.results[self.selected_index].reference)

    def on_key(self, event: Key) -> None:
        if isinstance(self.app.focused, Input):
            return
        if event.key == "escape":
            self.dismiss(None)
        elif event.key in {"down", "j"}:
            self.move_selection(1)
        elif event.key in {"up", "k"}:
            self.move_selection(-1)
        elif event.key == "enter":
            self.select_result()
        else:
            return
        event.prevent_default()
        event.stop()


class ManualMatchInput(Input):
    """Search field for the state-only manual catalogue chooser."""

    def on_key(self, event: Key) -> None:
        if event.key == "question_mark":
            self.app.action_show_help()
            event.prevent_default()
            event.stop()


class ManualMatchDialog(ModalScreen[ManualMatchChoice | None]):
    """Search and choose one catalogue identity without touching media."""

    def __init__(
        self,
        settings: Any,
        track: LibraryTrack,
        search_provider: ManualSearchProvider,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.track = track
        self._search_provider = search_provider
        self.results: tuple[CatalogueSearchResult, ...] = ()
        self.index = 0
        self._search_worker: Worker[tuple[CataloguePage | None, str | None]] | None = None

    def compose(self) -> Iterable[Widget]:
        with Container(id="manual-match-dialog"):
            yield Static("Match manually", id="library-dialog-title")
            yield Static(
                f"{self.track.title}\nChoose the catalogue recording for this local file.",
                id="manual-match-context",
                markup=False,
            )
            yield ManualMatchInput(
                value=self.track.title,
                placeholder="Catalogue search",
                id="manual-match-query",
            )
            with VerticalScroll(id="manual-match-scroll"):
                yield Static("Searching catalogue…", id="manual-match-results", markup=False)
            yield Static(
                "↑/↓ Choose · Enter Save locked match · / Refine search · Esc Cancel",
                id="library-dialog-help",
                markup=False,
            )

    def on_mount(self) -> None:
        self.query_one("#manual-match-query", Input).focus()
        self._start_search(self.track.title)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        query = event.value.strip()
        if query:
            self._start_search(query)

    def _start_search(self, query: str) -> None:
        self.results = ()
        self.index = 0
        self.query_one("#manual-match-results", Static).update("Searching catalogue…")
        self._search_worker = self._search(query)

    @work(thread=True, exclusive=True, group="manual-match-search", exit_on_error=False)
    def _search(self, query: str) -> tuple[CataloguePage | None, str | None]:
        try:
            return self._search_provider(
                self.settings,
                query,
                page=1,
                page_size=50,
                refresh=False,
            ), None
        except Exception as exc:
            return None, str(exc) or type(exc).__name__

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._search_worker:
            return
        if event.state is WorkerState.SUCCESS:
            page, error = event.worker.result
            self._search_worker = None
            if error or page is None:
                self.query_one("#manual-match-results", Static).update(
                    f"Catalogue search unavailable: {error or 'Unknown error'}\nNo changes were made."
                )
                return
            self.results = tuple(
                result
                for result in page.results
                if result.song_id is not None and result.title
            )
            self.index = 0
            self.set_focus(None)
            self._render_results()
        elif event.state is WorkerState.ERROR:
            self._search_worker = None
            self.query_one("#manual-match-results", Static).update(
                "Catalogue search stopped safely. No changes were made."
            )

    def _render_results(self) -> None:
        if not self.results:
            self.query_one("#manual-match-results", Static).update(
                "No usable catalogue candidates found. Press / to refine the search."
            )
            return
        lines: list[str] = []
        for index, result in enumerate(self.results):
            marker = ">" if index == self.index else " "
            category = result.category or "category unknown"
            era = result.era or "era unknown"
            length = result.length or "duration unknown"
            lines.append(
                f"{marker} {result.title}\n"
                f"    {category} · {era} · {length} · ID {result.song_id}"
            )
        self.query_one("#manual-match-results", Static).update(
            Text("\n".join(lines), no_wrap=False, overflow="ellipsis")
        )
        self.call_after_refresh(self._scroll_selection_into_view)

    def _scroll_selection_into_view(self) -> None:
        if not self.results:
            return
        scroll = self.query_one("#manual-match-scroll", VerticalScroll)
        scroll.scroll_to(y=self.index * 2, animate=False, immediate=True)

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            self.dismiss(None)
        elif event.key == "question_mark":
            self.app.action_show_help()
        elif event.key == "slash":
            self.query_one("#manual-match-query", Input).focus()
        elif isinstance(self.app.focused, Input):
            return
        elif event.key in {"down", "j"} and self.results:
            self.index = min(len(self.results) - 1, self.index + 1)
            self._render_results()
        elif event.key in {"up", "k"} and self.results:
            self.index = max(0, self.index - 1)
            self._render_results()
        elif event.key == "enter" and self.results:
            selected = self.results[self.index]
            self.dismiss(ManualMatchChoice(selected.song_id, selected.title or ""))
        elif event.key in {"1", "2", "3", "4", "5"}:
            pass
        else:
            return
        event.prevent_default()
        event.stop()


class MissingLibraryInput(Input):
    """Local filter input for the Missing Library modal."""

    def on_key(self, event: Key) -> None:
        if event.key == "escape":
            self.screen.set_focus(None)
            event.prevent_default()
            event.stop()
        elif event.key == "question_mark":
            self.app.action_show_help()
            event.prevent_default()
            event.stop()


class MissingLibraryDialog(ModalScreen[None]):
    """Identity-based, read-only catalogue gap view with explicit queue add."""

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
        self.index = 0
        self._load_worker: Worker[MissingLibraryReport] | None = None
        self._queue_worker: Worker[QueueAddResult | QueueBatchAddResult] | None = None
        self._adding = False

    def compose(self) -> Iterable[Widget]:
        with Container(id="missing-library-dialog"):
            yield Static("Missing Library", id="library-dialog-title")
            yield Static("Loading catalogue coverage…", id="missing-library-summary", markup=False)
            yield MissingLibraryInput(placeholder="Filter loaded recordings", id="missing-library-query")
            with Grid(id="missing-library-main"):
                with VerticalScroll(id="missing-library-list-scroll"):
                    yield Static("Loading…", id="missing-library-list", markup=False)
                with VerticalScroll(id="missing-library-detail-scroll"):
                    yield Static("The catalogue is loading in the background.", id="missing-library-detail", markup=False)
            yield Static("/ Filter · ↑/↓ Select · a Add to Downloads · Esc Close · ? Help", id="missing-library-help", markup=False)

    def on_mount(self) -> None:
        self.call_after_refresh(self.set_focus, None)
        self._load_worker = self._load_report()

    @work(thread=True, exclusive=True, group="missing-library-load", exit_on_error=False)
    def _load_report(self) -> MissingLibraryReport:
        return self._report_provider(self.settings, self.snapshot)

    @work(thread=True, exclusive=True, group="missing-library-queue", exit_on_error=False)
    def _queue_selected(self, selection: CatalogueSearchResult) -> QueueAddResult | QueueBatchAddResult:
        planned = self._queue_plan_provider(self.settings, (selection,))
        plan = getattr(planned, "plan", None)
        if plan is None:
            return planned
        return self._queue_add_provider(plan)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is self._load_worker:
            if event.state is WorkerState.SUCCESS:
                self.report = event.worker.result
                self._filter_results()
            elif event.state is WorkerState.ERROR:
                self.query_one("#missing-library-summary", Static).update("Catalogue coverage unavailable")
                self.query_one("#missing-library-list", Static).update("Unable to load the catalogue.")
                self.query_one("#missing-library-detail", Static).update("Your local Library was not changed.")
        elif event.worker is self._queue_worker:
            if event.state is WorkerState.SUCCESS:
                result = event.worker.result
                self._adding = False
                self.query_one("#missing-library-summary", Static).update(result.message)
                if result.ok:
                    invalidate = getattr(self.app, "invalidate_download_queue", None)
                    if callable(invalidate):
                        invalidate()
            elif event.state is WorkerState.ERROR:
                self._adding = False
                self.query_one("#missing-library-summary", Static).update("Unable to add this recording to Downloads.")

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "missing-library-query" and self.report is not None:
            self._filter_results()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "missing-library-query":
            self.set_focus(None)

    def _filter_results(self) -> None:
        if self.report is None:
            return
        query = self.query_one("#missing-library-query", Input).value.strip().casefold()
        self.results = tuple(
            item for item in self.report.recordings
            if not query or query in " ".join(
                filter(None, (item.title, item.category, item.era, item.album, " ".join(item.artists)))
            ).casefold()
        )
        self.index = min(self.index, max(0, len(self.results) - 1))
        self._render_report()

    def _render_report(self) -> None:
        report = self.report
        if report is None:
            return
        coverage = {
            CatalogueCoverage.COMPLETE: "Complete catalogue coverage",
            CatalogueCoverage.PARTIAL: "Partial catalogue coverage",
            CatalogueCoverage.UNAVAILABLE: "Catalogue unavailable",
        }[report.coverage]
        summary = (
            f"{report.missing_count} confirmed missing · {report.local_unknown_count} local Unknown · "
            f"{report.loaded_recording_count} catalogue recordings loaded · {coverage}"
        )
        if report.error:
            summary += f" · {report.error}"
        self.query_one("#missing-library-summary", Static).update(summary)
        if not self.results:
            message = "No missing recordings match this filter." if report.recordings else (
                "No confirmed missing recordings in the loaded catalogue."
                if report.complete else "No missing recordings can be confirmed from the loaded catalogue data."
            )
            self.query_one("#missing-library-list", Static).update(message)
            self.query_one("#missing-library-detail", Static).update(
                "Local Unknown tracks are not assumed to own any catalogue recording. Run Sync or match them manually."
            )
            return
        lines = []
        for index, item in enumerate(self.results):
            marker = ">" if index == self.index else " "
            category = item.category or "unknown category"
            lines.append(f"{marker} {(item.title or 'Untitled')[:32]:32} · {category}")
        self.query_one("#missing-library-list", Static).update(Text("\n".join(lines), no_wrap=True, overflow="ellipsis"))
        item = self.results[self.index]
        artists = ", ".join(item.artists) or "Unknown"
        fields = (
            item.title or "Untitled",
            "",
            f"Catalogue ID   {item.song_id}",
            f"Category       {item.category or 'Unknown'}",
            f"Artists        {artists}",
            f"Album / era    {item.album or item.era or 'Unknown'}",
            f"Duration       {item.length or 'Unknown'}",
            f"Download       {'Available' if item.downloadable else 'Unavailable'}",
            "",
            "This exact catalogue recording ID is not present among confirmed local identities.",
        )
        self.query_one("#missing-library-detail", Static).update(Text("\n".join(fields), overflow="ellipsis"))
        self.call_after_refresh(
            self.query_one("#missing-library-list-scroll", VerticalScroll).scroll_to,
            y=self.index, animate=False, immediate=True,
        )

    def on_key(self, event: Key) -> None:
        if isinstance(self.app.focused, Input):
            return
        if event.key in {"escape", "g"}:
            self.dismiss(None)
        elif event.key == "question_mark":
            self.app.action_show_help()
        elif event.key == "slash":
            self.query_one("#missing-library-query", Input).focus()
        elif event.key in {"down", "j"} and self.results:
            self.index = min(len(self.results) - 1, self.index + 1)
            self._render_report()
        elif event.key in {"up", "k"} and self.results:
            self.index = max(0, self.index - 1)
            self._render_report()
        elif event.key == "home" and self.results:
            self.index = 0
            self._render_report()
        elif event.key == "end" and self.results:
            self.index = len(self.results) - 1
            self._render_report()
        elif event.key == "a" and self.results and not self._adding:
            selected = self.results[self.index]
            if not selected.downloadable:
                self.query_one("#missing-library-summary", Static).update("This recording is not available to download.")
            else:
                self._adding = True
                self.query_one("#missing-library-summary", Static).update("Adding to Downloads…")
                self._queue_worker = self._queue_selected(selected)
        elif event.key in {"1", "2", "3", "4", "5"}:
            pass
        else:
            return
        event.prevent_default()
        event.stop()


class MaintenanceDialog(ModalScreen[LibrarySyncPlan | None]):
    """Cancel-first confirmation for an already non-mutating maintenance preview."""

    def __init__(
        self,
        plan: LibrarySyncPlan,
        *,
        lyrics_offer: bool = False,
        message: str | None = None,
    ) -> None:
        super().__init__()
        self.plan = plan
        self.lyrics_offer = lyrics_offer
        self.message = message
        self._choice = "cancel"
        self._confirmed = False

    def compose(self) -> Iterable[Widget]:
        problems = self.plan.unresolved_files + self.plan.no_lyrics_files + self.plan.analysis_failures
        count = self.plan.ready_files
        notice = f"{self.message}\n\n" if self.message else ""
        offer = "Lyrics are available for this song.\n\n" if self.lyrics_offer and count else ""
        body = (
            f"{notice}{offer}{count} song{'s' if count != 1 else ''} can be updated · "
            f"{problems} cannot be updated now\n\n"
            f"{self.plan.synced_files:2}  Synced lyrics available\n"
            f"{self.plan.plain_files:2}  Plain lyrics available\n"
            f"{self.plan.unresolved_files:2}  Could not be matched\n"
            f"{self.plan.no_lyrics_files:2}  Lyrics unavailable\n"
            f"{self.plan.analysis_failures:2}  Could not be checked\n\n"
            "No changes have been made."
        )
        with Container(id="library-dialog"):
            yield Static("Library maintenance", id="library-dialog-title")
            yield Static(body, id="library-dialog-body", markup=False)
            with Grid(id="library-dialog-actions"):
                yield LibraryDialogAction(
                    f"Update {count} song{'s' if count != 1 else ''}", "confirm", id="library-dialog-confirm"
                )
                yield LibraryDialogAction("Cancel", "cancel", id="library-dialog-cancel")

    def on_mount(self) -> None:
        self._render_choice()
        self.call_after_refresh(self.query_one("#library-dialog-cancel", LibraryDialogAction).focus)

    def _render_choice(self) -> None:
        confirm = self.query_one("#library-dialog-confirm", Static)
        cancel = self.query_one("#library-dialog-cancel", Static)
        confirm.update(f"[Update {self.plan.ready_files} song{'s' if self.plan.ready_files != 1 else ''}]" if self._choice == "confirm" else f"Update {self.plan.ready_files} song{'s' if self.plan.ready_files != 1 else ''}")
        cancel.update("[Cancel]" if self._choice == "cancel" else "Cancel")

    def on_library_dialog_action_activated(self, event: LibraryDialogAction.Activated) -> None:
        if not self._confirmed:
            self._choice = event.action
            self._render_choice()
            self._activate()

    def on_key(self, event: Key) -> None:
        if self._confirmed:
            event.prevent_default(); event.stop(); return
        if event.key in {"escape", "n"}:
            self._confirmed = True
            self.dismiss(None)
        elif event.key == "y" and self.plan.ready_files:
            self._choice = "confirm"; self._render_choice(); self._activate()
        elif event.key in {"left", "right", "tab", "shift+tab"} and self.plan.ready_files:
            self._choice = "confirm" if self._choice == "cancel" else "cancel"
            self._render_choice()
            target = "#library-dialog-confirm" if self._choice == "confirm" else "#library-dialog-cancel"
            self.query_one(target, LibraryDialogAction).focus()
        elif event.key == "enter":
            self._activate()
        elif event.key in {"1", "2", "3", "4", "5"}:
            pass
        else:
            return
        event.prevent_default(); event.stop()

    def _activate(self) -> None:
        if self._choice == "cancel" or not self.plan.ready_files:
            self._confirmed = True
            self.dismiss(None)
        elif not self._confirmed:
            self._confirmed = True
            self.dismiss(self.plan)


def _lrc_note(record: BackupRecord) -> str:
    count = record.lrc_count
    return f" and {count} .lrc file{'s' if count != 1 else ''}" if count else ""


class BackupBrowser(ModalScreen[BackupRecord | None]):
    """Read-only valid backup browser; choosing Restore returns a record."""

    def __init__(self, records: tuple[BackupRecord, ...]) -> None:
        super().__init__()
        self.records = tuple(reversed(records))
        self.index = 0

    def compose(self) -> Iterable[Widget]:
        with Container(id="library-dialog"):
            yield Static("Backups", id="library-dialog-title")
            yield Static("", id="library-dialog-body", markup=False)
            yield Static("↑/↓ select · r restore · Escape close", id="library-dialog-help", markup=False)

    def on_mount(self) -> None:
        self._render_records()

    def _render_records(self) -> None:
        if not self.records:
            self.query_one("#library-dialog-body", Static).update("No backups available")
            return
        lines = [f"{len(self.records)} valid backup{'s' if len(self.records) != 1 else ''}\n"]
        for index, record in enumerate(self.records):
            marker = ">" if index == self.index else " "
            stamp = record.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
            lines.append(f"{marker} {stamp} · {record.file_count} file{'s' if record.file_count != 1 else ''}{' · download' if record.from_download else ''}")
        self.query_one("#library-dialog-body", Static).update("\n".join(lines))

    def on_key(self, event: Key) -> None:
        if event.key == "escape": self.dismiss(None)
        elif event.key in {"down", "j"} and self.records: self.index = min(len(self.records) - 1, self.index + 1); self._render_records()
        elif event.key in {"up", "k"} and self.records: self.index = max(0, self.index - 1); self._render_records()
        elif event.key == "r" and self.records: self.dismiss(self.records[self.index])
        elif event.key in {"1", "2", "3", "4", "5"}: pass
        else: return
        event.prevent_default(); event.stop()


class RestoreDialog(ModalScreen[BackupRecord | None]):
    """Cancel-first destructive restore confirmation."""

    def __init__(self, record: BackupRecord) -> None:
        super().__init__(); self.record = record; self._choice = "cancel"; self._confirmed = False

    def compose(self) -> Iterable[Widget]:
        with Container(id="library-dialog"):
            yield Static("Restore backup?", id="library-dialog-title")
            yield Static(
                f"This will replace {self.record.file_count} current audio file{'s' if self.record.file_count != 1 else ''}{_lrc_note(self.record)}\nwith copies from the selected backup.",
                id="library-dialog-body", markup=False,
            )
            with Grid(id="library-dialog-actions"):
                yield LibraryDialogAction("Restore", "confirm", id="library-dialog-confirm")
                yield LibraryDialogAction("Cancel", "cancel", id="library-dialog-cancel")

    def on_mount(self) -> None:
        self._render_choice(); self.call_after_refresh(self.query_one("#library-dialog-cancel", LibraryDialogAction).focus)

    def _render_choice(self) -> None:
        self.query_one("#library-dialog-confirm", Static).update("[Restore]" if self._choice == "confirm" else "Restore")
        self.query_one("#library-dialog-cancel", Static).update("[Cancel]" if self._choice == "cancel" else "Cancel")

    def on_library_dialog_action_activated(self, event: LibraryDialogAction.Activated) -> None:
        if not self._confirmed: self._choice = event.action; self._render_choice(); self._activate()

    def on_key(self, event: Key) -> None:
        if self._confirmed: event.prevent_default(); event.stop(); return
        if event.key in {"escape", "n"}: self._confirmed = True; self.dismiss(None)
        elif event.key == "y": self._choice = "confirm"; self._render_choice(); self._activate()
        elif event.key in {"left", "right", "tab", "shift+tab"}:
            self._choice = "confirm" if self._choice == "cancel" else "cancel"; self._render_choice()
            self.query_one("#library-dialog-confirm" if self._choice == "confirm" else "#library-dialog-cancel", LibraryDialogAction).focus()
        elif event.key == "enter": self._activate()
        elif event.key in {"1", "2", "3", "4", "5"}: pass
        else: return
        event.prevent_default(); event.stop()

    def _activate(self) -> None:
        if self._choice == "cancel": self._confirmed = True; self.dismiss(None)
        elif not self._confirmed: self._confirmed = True; self.dismiss(self.record)


class RmpcDialog(ModalScreen[SettingsSnapshot | None]):
    """Read-only rmpc check with an explicit, cancel-first setup option."""

    def __init__(self, snapshot: SettingsSnapshot) -> None:
        super().__init__(); self.snapshot = snapshot; self._choice = "cancel"; self._confirmed = False

    @property
    def can_setup(self) -> bool:
        return (
            self.snapshot.rmpc.status is IntegrationStatus.DETECTED_NOT_CONFIGURED
            and self.snapshot.rmpc.config_exists
        )

    def compose(self) -> Iterable[Widget]:
        body = self.snapshot.rmpc.detail
        if self.can_setup:
            body += "\n\nSet up rmpc? This may update its configuration."
        elif (
            self.snapshot.rmpc.status is IntegrationStatus.DETECTED_NOT_CONFIGURED
            and not self.snapshot.rmpc.config_exists
        ):
            body += "\n\nOpen rmpc once to create its configuration, then check again."
        with Container(id="library-dialog"):
            yield Static("rmpc integration", id="library-dialog-title")
            yield Static(body, id="library-dialog-body", markup=False)
            with Grid(id="library-dialog-actions"):
                yield LibraryDialogAction("Set up rmpc", "confirm", id="library-dialog-confirm")
                yield LibraryDialogAction("Close", "cancel", id="library-dialog-cancel")

    def on_mount(self) -> None:
        self.query_one("#library-dialog-confirm", LibraryDialogAction).disabled = not self.can_setup
        self._render_choice(); self.call_after_refresh(self.query_one("#library-dialog-cancel", LibraryDialogAction).focus)

    def _render_choice(self) -> None:
        self.query_one("#library-dialog-confirm", Static).update("[Set up rmpc]" if self._choice == "confirm" else "Set up rmpc")
        self.query_one("#library-dialog-cancel", Static).update("[Close]" if self._choice == "cancel" else "Close")

    def on_library_dialog_action_activated(self, event: LibraryDialogAction.Activated) -> None:
        if event.action == "confirm" and not self.can_setup: return
        if not self._confirmed: self._choice = event.action; self._render_choice(); self._activate()

    def on_key(self, event: Key) -> None:
        if self._confirmed: event.prevent_default(); event.stop(); return
        if event.key in {"escape", "n"}: self._confirmed = True; self.dismiss(None)
        elif event.key == "y" and self.can_setup: self._choice = "confirm"; self._render_choice(); self._activate()
        elif event.key in {"left", "right", "tab", "shift+tab"} and self.can_setup:
            self._choice = "confirm" if self._choice == "cancel" else "cancel"; self._render_choice()
            self.query_one("#library-dialog-confirm" if self._choice == "confirm" else "#library-dialog-cancel", LibraryDialogAction).focus()
        elif event.key == "enter": self._activate()
        elif event.key in {"1", "2", "3", "4", "5"}: pass
        else: return
        event.prevent_default(); event.stop()

    def _activate(self) -> None:
        if self._choice == "cancel": self._confirmed = True; self.dismiss(None)
        elif self.can_setup and not self._confirmed: self._confirmed = True; self.dismiss(self.snapshot)


class LibraryMoreDialog(ModalScreen[str | None]):
    """Secondary tools stay available without crowding normal Library use."""

    _OPTIONS = (
        ("n", "Lyric updates"), ("g", "Missing Library"), ("v", "Verify Library"),
        ("b", "Backups"), ("p", "Player integration"), ("l", "Maintain lyrics"),
    )

    def __init__(self) -> None:
        super().__init__()
        self.index = 0

    def compose(self) -> Iterable[Widget]:
        with Container(id="library-dialog"):
            yield Static("More / Advanced", id="library-dialog-title")
            yield Static("Choose an occasional or recovery tool. These do not run automatically.", id="library-dialog-body", markup=False)
            yield Static("", id="library-more-options", markup=False)
            yield Static("↑/↓ Choose · Enter Open · Esc Close", id="library-more-help", markup=False)

    def on_mount(self) -> None:
        self._render_options()

    def _render_options(self) -> None:
        self.query_one("#library-more-options", Static).update(
            "\n".join(
                f"{'>' if position == self.index else ' '} {label}  ({key})"
                for position, (key, label) in enumerate(self._OPTIONS)
            )
        )

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "q"}:
            self.dismiss(None)
        elif event.key in {"down", "j"}:
            self.index = min(len(self._OPTIONS) - 1, self.index + 1)
            self._render_options()
        elif event.key in {"up", "k"}:
            self.index = max(0, self.index - 1)
            self._render_options()
        elif event.key == "enter":
            self.dismiss(self._OPTIONS[self.index][0])
        elif event.key in {key for key, _ in self._OPTIONS}:
            self.dismiss(event.key)
        else:
            return
        event.prevent_default()
        event.stop()


class ChangeMatchConfirmation(ModalScreen[bool]):
    """Explain replacement of an existing manual catalogue choice."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.track_title = title

    def compose(self) -> Iterable[Widget]:
        with Container(id="library-dialog"):
            yield Static("Change catalogue match?", id="library-dialog-title")
            yield Static(
                f"This will replace the saved catalogue choice for {self.track_title}. "
                "The new choice is saved only after you select a recording.",
                id="library-dialog-body", markup=False,
            )
            yield Static("Enter / y Continue · Esc Cancel", id="library-more-help", markup=False)

    def on_key(self, event: Key) -> None:
        if event.key in {"enter", "y"}:
            self.dismiss(True)
        elif event.key in {"escape", "n"}:
            self.dismiss(False)
        else:
            return
        event.prevent_default()
        event.stop()


class LibraryScreen(HubScreen):
    """Local library browser and safe maintenance centre."""

    BINDINGS = [Binding("/", "focus_search", "Search", show=False)]

    def action_refresh_library(self) -> None:
        self.sync_library()

    def __init__(
        self,
        settings: Any,
        *,
        snapshot_provider: SnapshotProvider,
        index_sync_provider: IndexSyncProvider,
        identity_provider: IdentityProvider,
        preview_provider: PreviewProvider,
        execution_provider: ExecutionProvider,
        backup_provider: BackupProvider,
        restore_provider: RestoreProvider,
        rmpc_status_provider: RmpcStatusProvider,
        rmpc_setup_provider: RmpcSetupProvider,
        manual_search_provider: ManualSearchProvider,
        catalogue_details_provider: CatalogueDetailsProvider = get_song_details_by_id,
        manual_identity_provider: ManualIdentityProvider = set_manual_identity,
        missing_library_provider: MissingLibraryProvider = get_missing_library,
        queue_plan_provider: QueuePlanProvider = plan_queue_batch_additions,
        queue_add_provider: QueueAddProvider = add_batch_to_download_queue,
        lyrics_search_provider: LyricsSearchProvider = build_lyrics_search_index,
    ) -> None:
        super().__init__("library", "Library")
        self.settings = settings
        self._snapshot_provider = snapshot_provider
        self._index_sync_provider = index_sync_provider
        self._identity_provider = identity_provider
        self._preview_provider = preview_provider
        self._execution_provider = execution_provider
        self._backup_provider = backup_provider
        self._restore_provider = restore_provider
        self._rmpc_status_provider = rmpc_status_provider
        self._rmpc_setup_provider = rmpc_setup_provider
        self._manual_search_provider = manual_search_provider
        self._catalogue_details_provider = catalogue_details_provider
        self._manual_identity_provider = manual_identity_provider
        self._missing_library_provider = missing_library_provider
        self._queue_plan_provider = queue_plan_provider
        self._queue_add_provider = queue_add_provider
        self._lyrics_search_provider = lyrics_search_provider
        self.snapshot: LibrarySnapshot | None = None
        self.filtered_tracks: tuple[LibraryTrack, ...] = ()
        self.selected_index = 0
        self.preview: LibrarySyncPlan | None = None
        self._details_mode = False
        self._details_action_index = 0
        self._snapshot_worker: Worker[SnapshotOutcome] | None = None
        self._identity_worker: Worker[IdentityOutcome] | None = None
        self._index_sync_worker: Worker[LibraryIndexSyncResult] | None = None
        self._pending_index_sync: LibraryIndexSyncResult | None = None
        self._preview_worker: Worker[PreviewOutcome] | None = None
        self._pending_snapshot: SnapshotOutcome | None = None
        self._pending_identity: IdentityOutcome | None = None
        self._pending_preview: PreviewOutcome | None = None
        self._preview_action: str | None = None
        self._execution_worker: Worker[ExecutionOutcome] | None = None
        self._backup_worker: Worker[BackupOutcome] | None = None
        self._restore_worker: Worker[tuple[int | None, str | None]] | None = None
        self._restore_lrc_note = ""
        self._rmpc_worker: Worker[tuple[SettingsSnapshot | None, str | None]] | None = None
        self._rmpc_setup_worker: Worker[tuple[Path | None, str | None]] | None = None
        self._snapshot_action = "scan"
        self._maintenance_completed = 0
        self._maintenance_total = 0
        self._completion_message: tuple[str, bool] | None = None
        self._identify_requested = False
        self._manual_identity_worker: Worker[ManualIdentityOutcome] | None = None
        self._manual_track: LibraryTrack | None = None

    def compose_content(self) -> Iterable[Widget]:
        yield Static(
            "0 tracks · 0 follow-ups · 0 errors\n"
            "Lyrics to improve 0 · Fully covered 0 · Catalogue unknown 0 · "
            "MP3 0 · FLAC 0 · M4A 0",
            id="library-summary",
            markup=False,
        )
        yield Static("Loading local audio library…", id="library-status", markup=False)
        with Grid(id="library-controls"):
            with Vertical(classes="library-filter"):
                yield Static("Local search", classes="filter-label")
                yield LibraryInput(placeholder="Optional title or filename", id="library-query")
            with Vertical(classes="library-filter"):
                yield Static("Status", classes="filter-label")
                yield LibrarySelect(_FILTER_OPTIONS, value=LibraryFilter.ALL.value, allow_blank=False, id="library-filter")
        with Grid(id="library-main"):
            with Container(classes="library-panel", id="library-tracks-panel"):
                yield Static("Tracks · loading", classes="panel-title", id="library-tracks-title")
                with VerticalScroll(id="library-tracks-scroll"):
                    yield Static("Loading tracks…", id="library-tracks", markup=False)
            with Container(classes="library-panel", id="library-details-panel"):
                yield Static("Track details", classes="panel-title")
                with VerticalScroll(id="library-details-scroll"):
                    yield Static("Select a track to inspect it.", id="library-details", markup=False)
        yield Static("Refresh never silently changes audio, tags, or lyrics.", id="library-preview", markup=False)
        yield Static("/ Search · f Search Lyrics · n Lyric Updates · r Refresh Library · ↑↓ Move · Enter Open Song · ? Help", id="library-position", markup=False)

    def action_focus_search(self) -> None:
        self.query_one("#library-query", Input).focus()

    def on_screen_resume(self, event: ScreenResume) -> None:
        self.call_after_refresh(self.set_focus, None)
        if self._pending_index_sync is not None:
            outcome, self._pending_index_sync = self._pending_index_sync, None
            self._apply_index_sync(outcome)
        if self._pending_snapshot is not None:
            outcome, self._pending_snapshot = self._pending_snapshot, None
            self._apply_snapshot(outcome)
        elif self.snapshot is None and self._snapshot_worker is None:
            self.refresh_snapshot(identify=False)
        if self._pending_preview is not None:
            outcome, self._pending_preview = self._pending_preview, None
            self._apply_preview(outcome)
        if self._pending_identity is not None:
            outcome, self._pending_identity = self._pending_identity, None
            self._apply_identity(outcome)

    def refresh_snapshot(self, *, identify: bool = True) -> None:
        if self._index_sync_worker is not None and not self._index_sync_worker.is_finished:
            self._set_status("Library Sync is running; the view will update when it finishes.")
            return
        if self.snapshot is None:
            self.query_one("#library-tracks", Static).update("Loading tracks…")
            self.query_one("#library-details", Static).update("Waiting for library data…")
        self.preview = None
        self.query_one("#library-preview", Static).update("Sync Library updates the catalogue view without changing audio or lyrics.")
        self._identify_requested = identify and self._snapshot_action != "verify"
        self._set_status("Verifying library…" if self._snapshot_action == "verify" else "Scanning library…")
        self._snapshot_worker = self._load_snapshot()

    def invalidate_snapshot(self) -> None:
        self.snapshot = None
        self.preview = None
        self._snapshot_worker = None
        self._identity_worker = None
        self._manual_identity_worker = None
        self._manual_track = None
        self._preview_worker = None
        self._pending_snapshot = None
        self._pending_identity = None
        self._pending_preview = None

    def sync_library(self) -> None:
        if self._index_sync_worker is not None and not self._index_sync_worker.is_finished:
            self._set_status("Library Sync is already running.")
            return
        self._snapshot_worker = None
        self._identity_worker = None
        self._set_status("Syncing library…")
        self._index_sync_worker = self._run_index_sync(self.snapshot)

    @work(thread=True, exclusive=True, group="library-index-sync", exit_on_error=False)
    def _run_index_sync(self, previous: LibrarySnapshot | None) -> LibraryIndexSyncResult:
        return self._index_sync_provider(self.settings, previous_snapshot=previous)

    def _apply_index_sync(self, result: LibraryIndexSyncResult) -> None:
        self._index_sync_worker = None
        self._identify_requested = False
        self._apply_snapshot(SnapshotOutcome(result.snapshot))
        self._set_status(result.summary, error=bool(result.error or result.failed))

    def _open_more(self) -> None:
        self.app.push_screen(LibraryMoreDialog(), self._more_selected)

    def _more_selected(self, key: str | None) -> None:
        if key is None:
            return
        if key == "n": self._open_lyrics_updates()
        elif key == "g": self._open_missing_library()
        elif key == "v":
            self._snapshot_action = "verify"
            self.refresh_snapshot(identify=False)
        elif key == "b": self._open_backups()
        elif key == "p": self._check_rmpc()
        elif key == "l": self.generate_preview(action="maintain")

    @work(thread=True, exclusive=True, group="library-snapshot", exit_on_error=False)
    def _load_snapshot(self) -> SnapshotOutcome:
        try:
            if self._snapshot_action == "verify":
                forget_hashes()  # Verify always reads every file in full.
            return SnapshotOutcome(self._snapshot_provider(self.settings))
        except Exception as exc:
            return SnapshotOutcome(error=str(exc) or type(exc).__name__)

    def generate_preview(self, *, action: str = "preview", selected_path: Path | None = None) -> None:
        if self.snapshot is None:
            self._set_status("Load the library before generating a sync preview.", error=True)
            return
        self._preview_action = action
        self.query_one("#library-preview", Static).update("Checking library needs… · No files are being changed")
        self._preview_worker = self._load_preview(selected_path)

    @work(thread=True, exclusive=True, group="library-preview", exit_on_error=False)
    def _load_preview(self, selected_path: Path | None = None) -> PreviewOutcome:
        try:
            if selected_path is None:
                if self._preview_action != "maintain" or self.snapshot is None:
                    return PreviewOutcome(self._preview_provider(self.settings))
                protected_paths = tuple(
                    track.path
                    for track in self.snapshot.tracks
                    if track.fully_covered
                    and track.match_status is LibraryMatchStatus.UNMATCHED
                )
                return PreviewOutcome(
                    self._preview_provider(
                        self.settings,
                        protected_paths=protected_paths,
                    )
                )
            return PreviewOutcome(
                self._preview_provider(
                    self.settings,
                    refresh=True,
                    selected_paths=(selected_path,),
                )
            )
        except Exception as exc:
            return PreviewOutcome(error=str(exc) or type(exc).__name__)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is self._index_sync_worker:
            if event.state is WorkerState.SUCCESS:
                if self._can_render():
                    self._apply_index_sync(event.worker.result)
                else:
                    self._pending_index_sync = event.worker.result
            elif event.state is WorkerState.ERROR:
                self._index_sync_worker = None
                self._set_status("Library Sync stopped safely. Please try again.", error=True)
        elif event.worker is self._snapshot_worker:
            if event.state is WorkerState.SUCCESS:
                outcome = event.worker.result
                if self._can_render():
                    self._apply_snapshot(outcome)
                else:
                    self._pending_snapshot = outcome
            elif event.state is WorkerState.ERROR:
                outcome = SnapshotOutcome(error="Library scan stopped unexpectedly")
                if self._can_render():
                    self._apply_snapshot(outcome)
                else:
                    self._pending_snapshot = outcome
        elif event.worker is self._identity_worker:
            if event.state is WorkerState.SUCCESS:
                outcome = event.worker.result
                if self._can_render():
                    self._apply_identity(outcome)
                else:
                    self._pending_identity = outcome
            elif event.state is WorkerState.ERROR:
                outcome = IdentityOutcome(error="Catalogue identification stopped unexpectedly")
                if self._can_render():
                    self._apply_identity(outcome)
                else:
                    self._pending_identity = outcome
        elif event.worker is self._manual_identity_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_manual_identity(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._apply_manual_identity(
                    ManualIdentityOutcome(error="Catalogue match update stopped safely.")
                )
        elif event.worker is self._preview_worker:
            if event.state is WorkerState.SUCCESS:
                outcome = event.worker.result
                if self._can_render():
                    self._apply_preview(outcome)
                else:
                    self._pending_preview = outcome
            elif event.state is WorkerState.ERROR:
                outcome = PreviewOutcome(error="Maintenance preview stopped unexpectedly")
                if self._can_render():
                    self._apply_preview(outcome)
                else:
                    self._pending_preview = outcome
        elif event.worker is self._execution_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_execution(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._apply_execution(ExecutionOutcome(error="Library maintenance stopped unexpectedly."))
        elif event.worker is self._backup_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_backups(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._apply_backups(BackupOutcome(error="Backups could not be inspected."))
        elif event.worker is self._restore_worker:
            if event.state is WorkerState.SUCCESS:
                count, error = event.worker.result
                self._apply_restore(count, error)
            elif event.state is WorkerState.ERROR:
                self._apply_restore(None, "Restore stopped unexpectedly.")
        elif event.worker is self._rmpc_worker and event.state is WorkerState.SUCCESS:
            snapshot, error = event.worker.result
            self._rmpc_worker = None
            if error or snapshot is None: self._set_status(f"rmpc check failed: {error or 'Unknown error'}", error=True)
            else: self.app.push_screen(RmpcDialog(snapshot), self._rmpc_dialog_closed)
        elif event.worker is self._rmpc_worker and event.state is WorkerState.ERROR:
            self._rmpc_worker = None
            self._set_status("rmpc check stopped unexpectedly.", error=True)
        elif event.worker is self._rmpc_setup_worker and event.state is WorkerState.SUCCESS:
            path, error = event.worker.result
            self._rmpc_setup_worker = None
            self._set_status(f"rmpc setup failed safely: {error}", error=True) if error else self._set_status(f"rmpc setup complete · previous config backed up at {path}")
        elif event.worker is self._rmpc_setup_worker and event.state is WorkerState.ERROR:
            self._rmpc_setup_worker = None
            self._set_status("rmpc setup stopped safely.", error=True)

    def _can_render(self) -> bool:
        if not self.is_mounted or not list(self.query("#library-summary")):
            return False
        try:
            return self.app.screen is self
        except Exception:
            return False

    def _apply_snapshot(self, outcome: SnapshotOutcome) -> None:
        if outcome.error or outcome.snapshot is None:
            self._set_status(f"Library unavailable: {outcome.error or 'Unknown library error'}", error=True)
            if self.snapshot is None:
                self.filtered_tracks = ()
                self.query_one("#library-tracks-title", Static).update("Tracks · unavailable")
                self.query_one("#library-tracks", Static).update("Unable to load local tracks.")
                self.query_one("#library-details", Static).update("Track details are unavailable.")
            return

        previous_reference = self.selected_track.reference if self.selected_track else None
        self.snapshot = outcome.snapshot
        self.set_focus(None)
        self.preview = None
        self._details_mode = False
        self._details_action_index = 0
        self.remove_class("-details-mode")
        self._render_summary()
        self._apply_local_filter(preferred_reference=previous_reference)
        action, self._snapshot_action = self._snapshot_action, "scan"
        completion, self._completion_message = self._completion_message, None
        if not outcome.snapshot.directory_exists:
            self._set_status(outcome.snapshot.warnings[0], error=True)
        elif not outcome.snapshot.tracks:
            self._set_status("No supported MP3, FLAC, or M4A tracks found.")
        elif outcome.snapshot.warnings:
            self._set_status(" ".join(outcome.snapshot.warnings), error=True)
        elif completion is not None:
            self._set_status(completion[0], error=completion[1])
        elif action == "verify":
            marks = [_attention(track) for track in outcome.snapshot.tracks]
            self._set_status(
                f"Verification complete · {sum(mark != ' ' for mark in marks)} follow-ups · "
                f"{marks.count('!')} errors"
            )
            if outcome.snapshot.needs_attention_count:
                self.query_one("#library-filter", Select).value = LibraryFilter.ATTENTION.value
        else:
            self._set_status(
                f"Library refreshed · {outcome.snapshot.total_track_count} "
                f"song{'s' if outcome.snapshot.total_track_count != 1 else ''} found"
            )
        identify = self._identify_requested
        self._identify_requested = False
        if identify and outcome.snapshot.unmatched_count:
            unknown = tuple(
                track
                for track in outcome.snapshot.tracks
                if track.match_status is LibraryMatchStatus.UNMATCHED
            )
            self._set_status(
                f"Library refreshed · {outcome.snapshot.total_track_count} "
                f"song{'s' if outcome.snapshot.total_track_count != 1 else ''} found · "
                f"Identifying {len(unknown)} catalogue entr{'y' if len(unknown) == 1 else 'ies'}…"
            )
            self._identity_worker = self._identify_unknown(unknown)

    @work(thread=True, exclusive=True, group="library-identity", exit_on_error=False)
    def _identify_unknown(self, tracks: tuple[LibraryTrack, ...]) -> IdentityOutcome:
        try:
            return IdentityOutcome(self._identity_provider(self.settings, tracks))
        except Exception as exc:
            return IdentityOutcome(error=str(exc) or type(exc).__name__)

    def _apply_identity(self, outcome: IdentityOutcome) -> None:
        self._identity_worker = None
        snapshot = self.snapshot
        if outcome.error or outcome.result is None:
            self._set_status(
                "Catalogue identification unavailable · Local library health is still available",
                error=True,
            )
            return
        result = outcome.result
        if result.identified:
            message = (
                f"Catalogue identification complete · {result.identified} "
                f"song{'s' if result.identified != 1 else ''} identified"
            )
            remaining = result.unknown + result.failed
            if remaining:
                message += f" · {remaining} remain unknown"
            self._completion_message = (message, bool(result.failed))
            self.refresh_snapshot(identify=False)
            return
        count = snapshot.total_track_count if snapshot is not None else result.inspected
        if result.failed:
            self._set_status(
                f"Library refreshed · {count} song{'s' if count != 1 else ''} found · "
                "Catalogue identification unavailable",
                error=True,
            )
        else:
            self._set_status(
                f"Library refreshed · {count} song{'s' if count != 1 else ''} found · "
                f"{result.unknown} catalogue match{'es' if result.unknown != 1 else ''} remain unknown"
            )

    def _apply_preview(self, outcome: PreviewOutcome) -> None:
        if outcome.error or outcome.plan is None:
            self.preview = None
            self.query_one("#library-preview", Static).update(
                f"Preview failed: {outcome.error or 'Unknown preview error'} · Preview only — no files changed"
            )
            self._set_status("Maintenance preview unavailable.", error=True)
            self._render_details()
            return
        self.preview = outcome.plan
        plan = outcome.plan
        unavailable_locks = {
            item.path
            for item in plan.tracks
            if item.identity_locked
            and item.error
            and "manually selected catalogue recording is unavailable"
            in item.error.casefold()
        }
        if unavailable_locks and self.snapshot is not None:
            marker = "The manually selected catalogue recording is unavailable."
            self.snapshot = replace(
                self.snapshot,
                tracks=tuple(
                    replace(
                        track,
                        warning=(
                            f"{track.warning} {marker}" if track.warning else marker
                        ),
                    )
                    if track.path in unavailable_locks
                    and marker.casefold() not in (track.warning or "").casefold()
                    else track
                    for track in self.snapshot.tracks
                ),
            )
            self._render_summary()
            self._apply_local_filter(preferred_reference=self.selected_track.reference if self.selected_track else None)
        lrc = plan.synced_files if plan.options.rmpc_enabled else 0
        lrc_destination = " · LRC beside each song" if lrc else ""
        self.query_one("#library-preview", Static).update(
            f"Preview only — no files changed · Current {plan.unchanged_files} · Update {plan.ready_files} "
            f"(Synced {plan.synced_files}, Plain {plan.plain_files}) · LRC {lrc} · "
            f"Unresolved {plan.unresolved_files} · No lyrics {plan.no_lyrics_files} · Errors {plan.analysis_failures}"
            f"{lrc_destination}"
        )
        self._set_status("Maintenance preview ready. No files were changed.")
        self._render_details()
        action, self._preview_action = self._preview_action, None
        if action in {"maintain", "selected"} and self.app.screen is self:
            if plan.ready_files or plan.unresolved_files or plan.no_lyrics_files or plan.analysis_failures:
                self.app.push_screen(
                    MaintenanceDialog(plan, lyrics_offer=action == "selected"),
                    self._maintenance_dialog_closed,
                )
            else:
                self._set_status("Your library is up to date." if action == "maintain" else "This song is up to date.")

    @property
    def selected_track(self) -> LibraryTrack | None:
        if not self.filtered_tracks:
            return None
        return self.filtered_tracks[self.selected_index]

    def _render_summary(self) -> None:
        snapshot = self.snapshot
        if snapshot is None:
            return
        marks = [_attention(track) for track in snapshot.tracks]
        errors = marks.count("!")
        follow_ups = marks.count("~")
        ready = snapshot.total_track_count - errors - follow_ups
        song_word = "song" if snapshot.total_track_count == 1 else "songs"
        self.query_one("#library-summary", Static).update(
            f"{snapshot.total_track_count} {song_word} · {ready} ready · "
            f"{follow_ups} need attention · {errors} errors\n"
            f"MP3 {snapshot.format_count('MP3')} · "
            f"FLAC {snapshot.format_count('FLAC')} · M4A {snapshot.format_count('M4A')}"
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.set_focus(None)
        self._apply_local_filter()

    def on_select_changed(self, event: Select.Changed) -> None:
        self._apply_local_filter()

    def _apply_local_filter(self, *, preferred_reference: str | None = None) -> None:
        if self.snapshot is None:
            return
        current_reference = preferred_reference or (self.selected_track.reference if self.selected_track else None)
        query = self.query_one("#library-query", Input).value.strip().casefold()
        raw_filter = self.query_one("#library-filter", Select).value
        selected_filter = LibraryFilter(str(raw_filter)) if raw_filter is not Select.BLANK else LibraryFilter.ALL
        tracks = tuple(
            track for track in self.snapshot.tracks
            if _matches_filter(track, selected_filter)
            and (not query or query in track.title.casefold() or query in track.filename.casefold())
        )
        self.filtered_tracks = tracks
        self.selected_index = next(
            (index for index, track in enumerate(tracks) if track.reference == current_reference),
            0,
        )
        self._render_tracks()
        self._render_details()
        self._update_position()
        self.query_one("#library-tracks-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
        if tracks:
            self.call_after_refresh(self._scroll_selection_into_view)

    def _render_tracks(self) -> None:
        self.query_one("#library-tracks-title", Static).update(
            f"Tracks · {len(self.filtered_tracks)} of "
            f"{self.snapshot.total_track_count if self.snapshot else 0} · ! error · ~ follow-up"
        )
        if not self.filtered_tracks:
            message = "No tracks match the local search or filter." if self.snapshot and self.snapshot.tracks else "No supported audio tracks found."
            self.query_one("#library-tracks", Static).update(message)
            return
        lines = []
        for index, track in enumerate(self.filtered_tracks):
            marker = ">" if index == self.selected_index else " "
            attention = _attention(track)
            lines.append(
                f"{marker}{attention} {track.title[:30]:30} · {_match_label(track):9} · "
                f"{_lyric_label(track.lyric_status):13} · LRC {_lrc_label(track.lrc_status)}"
            )
        self.query_one("#library-tracks", Static).update(
            Text("\n".join(lines), no_wrap=True, overflow="ellipsis")
        )

    def _render_details(self) -> None:
        track = self.selected_track
        details = self.query_one("#library-details", Static)
        self.query_one("#library-details-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
        if track is None:
            details.update("No track selected.")
            return
        lines = [
            track.title,
            "",
            f"Filename       {track.filename}",
            f"Format         {track.media_format}",
            f"Artist         {track.artist or 'Not available'}",
            f"Album          {track.album or 'Not available'}",
            f"Relative path  {track.relative_path}",
            f"Full path      {track.path}",
            f"Duration       {_duration(track.duration_seconds)}",
            f"Coverage       {'Fully covered' if track.fully_covered else _coverage_label(track)}",
            "",
            "Catalogue",
            f"  {'✓ Matched · ' + (track.matched_title or _match_label(track)) if track.match_status is LibraryMatchStatus.MATCHED else '? Needs your choice'}",
            f"  {'>' if self._details_mode and self._details_action_index == 0 else ' '} [Change Match]",
            "",
            "Lyrics",
            f"  {'✓ ' + _lyric_label(track.lyric_status) if track.lyric_status is not LibraryLyricStatus.NONE else '✗ Missing lyrics'}",
            (
                f"  {'>' if self._details_mode and self._details_action_index == 1 else ' '} "
                + ("[View / Replace Lyrics]" if track.lyric_status is not LibraryLyricStatus.NONE else "[Add Lyrics]")
            ),
        ]
        if track.lrc_status is not LibraryLrcStatus.MISSING or track.lrc_path:
            lines.append(f"Lyrics source  {_lrc_label(track.lrc_status)} · {track.lrc_path or 'embedded'}")
        if track.warning:
            lines.extend(("", f"Warning        {track.warning}"))
        if track.match_status is LibraryMatchStatus.UNMATCHED:
            lines.extend(("", "Use Change Match to choose the correct recording, or leave it unresolved."))
        lines.extend((
            "",
            f"  {'>' if self._details_mode and self._details_action_index == 2 else ' '} [More / Advanced]",
        ))
        if self.preview is not None:
            lines.extend(("", "Preview · no changes until confirmed", _track_preview_text(self.preview, track.path)))
        details.update(Text("\n".join(lines), overflow="ellipsis"))

    def _update_position(self) -> None:
        if not self.filtered_tracks:
            self.query_one("#library-position", Static).update("/ Search · f Search Lyrics · n Lyric Updates · r Refresh Library · x More · ? Help")
            return
        suffix = "↑↓ Choose · Enter Open · Esc Back · ? Help" if self._details_mode else "/ Search · f Search Lyrics · n Lyric Updates · r Refresh Library · x More · ↑↓ Move · Enter Open Song · ? Help"
        self.query_one("#library-position", Static).update(
            f"Track {self.selected_index + 1} of {len(self.filtered_tracks)} · {suffix}"
        )

    def on_key(self, event: Key) -> None:
        if any(select.expanded for select in self.query(Select)):
            return
        if isinstance(self.app.focused, Select) or (
            isinstance(self.app.focused, Input)
            and not (isinstance(self.app.focused, LibraryInput) and not self.app.focused.value)
        ):
            return
        if event.key in {"r", "s"}:
            self.sync_library()
        elif event.key == "x":
            self._open_more()
        elif event.key == "f":
            self._open_lyrics_search()
        elif event.key == "a" and self._details_mode and self.selected_track is not None:
            self.generate_preview(action="selected", selected_path=self.selected_track.path)
        elif event.key == "g":
            self._open_missing_library()
        elif event.key == "n":
            self._open_lyrics_updates()
        elif event.key == "v":
            self._snapshot_action = "verify"
            self.refresh_snapshot()
        elif event.key == "b":
            self._open_backups()
        elif event.key == "p":
            self._check_rmpc()
        elif event.key == "c" and self.selected_track is not None:
            self._change_match()
        elif event.key == "l" and self.selected_track is not None:
            self.generate_preview(action="selected", selected_path=self.selected_track.path)
        elif event.key == "escape" and self._details_mode:
            self._details_mode = False
            self.remove_class("-details-mode")
            self._render_details()
            self._update_position()
        elif event.key in ("down", "j") and self._details_mode:
            self._details_action_index = min(2, self._details_action_index + 1)
            self._render_details()
        elif event.key in ("up", "k") and self._details_mode:
            self._details_action_index = max(0, self._details_action_index - 1)
            self._render_details()
        elif event.key == "enter" and self._details_mode and self.selected_track is not None:
            if self._details_action_index == 0:
                self._change_match()
            elif self._details_action_index == 1:
                self.generate_preview(action="selected", selected_path=self.selected_track.path)
            else:
                self._open_more()
        elif event.key == "enter" and self.selected_track is not None:
            self._details_mode = True
            self._details_action_index = 0
            self.add_class("-details-mode")
            self.query_one("#library-details-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
            self._render_details()
            self._update_position()
        elif event.key in ("down", "j"):
            self._select_track(self.selected_index + 1)
        elif event.key in ("up", "k"):
            self._select_track(self.selected_index - 1)
        elif event.key == "home":
            self._select_track(0)
        elif event.key == "end":
            self._select_track(len(self.filtered_tracks) - 1)
        elif event.key in ("pagedown", "pageup") and self._details_mode:
            scroll = self.query_one("#library-details-scroll", VerticalScroll)
            (scroll.scroll_page_down if event.key == "pagedown" else scroll.scroll_page_up)(animate=False)
        elif event.key in ("pagedown", "pageup"):
            scroll = self.query_one("#library-tracks-scroll", VerticalScroll)
            step = max(1, scroll.size.height - 1)
            self._select_track(self.selected_index + (step if event.key == "pagedown" else -step))
        else:
            return
        event.prevent_default()
        event.stop()

    def _open_lyrics_search(self) -> None:
        if self.snapshot is None:
            self._set_status("Load the library before searching lyrics.", error=True)
            return
        self.app.push_screen(
            LyricsSearchDialog(
                self.settings,
                self.snapshot,
                index_provider=self._lyrics_search_provider,
            ),
            self._lyrics_search_closed,
        )

    def _open_lyrics_updates(self) -> None:
        if self.snapshot is None:
            self._set_status("Load the library before checking for lyric updates.", error=True)
            return
        self.app.push_screen(LyricsUpdatesDialog(self.settings, self.snapshot), self._lyrics_updates_closed)

    def _lyrics_updates_closed(self, changed: bool | None) -> None:
        if changed:
            self._set_status("Lyric updates applied. Refreshing the Library…")
            self.refresh_snapshot(identify=False)
        else:
            self._set_status("Lyric Updates closed. No files were changed.")

    def _lyrics_search_closed(self, reference: str | None) -> None:
        if reference is None:
            self._set_status("Lyrics Search closed. No files were changed.")
            return
        self.query_one("#library-query", Input).value = ""
        self.query_one("#library-filter", Select).value = LibraryFilter.ALL.value
        self._apply_local_filter(preferred_reference=reference)
        if self.selected_track is None or self.selected_track.reference != reference:
            self._set_status("That track is no longer in the current Library view.", error=True)
            return
        self._details_mode = True
        self.add_class("-details-mode")
        self._render_details()
        self._update_position()
        self._set_status(f"Opened {self.selected_track.title} from Lyrics Search.")

    def _open_missing_library(self) -> None:
        if self.snapshot is None:
            self._set_status("Load the library before checking Missing Library.", error=True)
            return
        self.app.push_screen(
            MissingLibraryDialog(
                self.settings,
                self.snapshot,
                report_provider=self._missing_library_provider,
                queue_plan_provider=self._queue_plan_provider,
                queue_add_provider=self._queue_add_provider,
            )
        )

    def _open_manual_match(self, track: LibraryTrack | None = None) -> None:
        track = track or self.selected_track
        if track is None or (
            self._manual_identity_worker is not None
            and not self._manual_identity_worker.is_finished
        ):
            return
        self._manual_track = track
        self.app.push_screen(
            ManualMatchDialog(self.settings, track, self._manual_search_provider),
            self._manual_match_closed,
        )

    def _change_match(self, track: LibraryTrack | None = None) -> None:
        track = track or self.selected_track
        if track is None:
            return
        if track.identity_locked:
            self.app.push_screen(
                ChangeMatchConfirmation(track.title),
                lambda confirmed: self._open_manual_match(track) if confirmed else None,
            )
        else:
            self._open_manual_match(track)

    def _manual_match_closed(self, choice: ManualMatchChoice | None) -> None:
        track, self._manual_track = self._manual_track, None
        if choice is None:
            self._set_status("Manual catalogue matching cancelled. No changes were made.")
            return
        if track is None:
            self._set_status("The selected track is no longer available.", error=True)
            return
        self._set_status("Saving manual catalogue match…")
        self._manual_identity_worker = self._save_manual_identity(track, choice)

    @work(thread=True, exclusive=True, group="manual-identity-write", exit_on_error=False)
    def _save_manual_identity(
        self,
        track: LibraryTrack,
        choice: ManualMatchChoice,
    ) -> ManualIdentityOutcome:
        try:
            return ManualIdentityOutcome(
                self._manual_identity_provider(
                    self.settings,
                    track,
                    song_id=choice.song_id,
                    api_name=choice.api_name,
                ),
                action="match",
            )
        except Exception as exc:
            return ManualIdentityOutcome(error=str(exc) or type(exc).__name__, action="match")

    def _apply_manual_identity(self, outcome: ManualIdentityOutcome) -> None:
        self._manual_identity_worker = None
        if outcome.error or outcome.result is None:
            self._set_status(
                f"Catalogue match was not changed: {outcome.error or 'Unknown error'}",
                error=True,
            )
            return
        message = f"Manual catalogue match saved and locked · {outcome.result.api_name}"
        self._completion_message = (message, False)
        self.refresh_snapshot(identify=False)

    def _select_track(self, index: int) -> None:
        if not self.filtered_tracks:
            return
        self.selected_index = max(0, min(len(self.filtered_tracks) - 1, index))
        self._render_tracks()
        self._render_details()
        self._update_position()
        self.call_after_refresh(self._scroll_selection_into_view)

    def _scroll_selection_into_view(self) -> None:
        if not self.filtered_tracks:
            return
        scroll = self.query_one("#library-tracks-scroll", VerticalScroll)
        scroll.scroll_to_region(
            Region(0, self.selected_index, max(1, scroll.virtual_size.width), 1),
            animate=False,
            immediate=True,
            x_axis=False,
        )

    def _set_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#library-status", Static)
        status.update(message)
        status.set_class(error, "-error")

    def _maintenance_dialog_closed(self, plan: LibrarySyncPlan | None) -> None:
        if plan is None:
            self._set_status("Library maintenance cancelled. No files were changed.")
            return
        if self._execution_worker is not None:
            return
        self._maintenance_completed = 0
        self._maintenance_total = plan.ready_files
        self._set_status(f"Maintaining library… 0 / {plan.ready_files} songs")
        self._execution_worker = self._execute_maintenance(plan)

    @work(thread=True, exclusive=True, group="library-maintenance", exit_on_error=False)
    def _execute_maintenance(self, plan: LibrarySyncPlan) -> ExecutionOutcome:
        try:
            return ExecutionOutcome(self._execution_provider(plan, progress=self._maintenance_progress))
        except Exception as exc:
            return ExecutionOutcome(error=str(exc) or type(exc).__name__)

    def _maintenance_progress(self, event: SyncEvent) -> None:
        if event.kind not in {SyncEventKind.TRACK_COMPLETED, SyncEventKind.TRACK_FAILED}:
            return
        self._maintenance_completed += 1
        title = event.path.stem if event.path is not None else ""
        try:
            self.app.call_from_thread(
                self._set_status,
                f"Maintaining library… {self._maintenance_completed} / {self._maintenance_total} songs · {title}",
            )
        except RuntimeError:
            pass

    def _apply_execution(self, outcome: ExecutionOutcome) -> None:
        self._execution_worker = None
        if outcome.error or outcome.result is None:
            self._set_status(f"Library maintenance failed safely: {outcome.error or 'Unknown error'}", error=True)
            return
        result = outcome.result
        remaining = result.failed_files + result.plan.unresolved_files + result.plan.no_lyrics_files
        updated_word = "song" if result.updated_files == 1 else "songs"
        message = f"Library updated · {result.updated_files} {updated_word} updated"
        if remaining:
            message += f" · {remaining} could not be updated"
        if result.warnings:
            message += f" · {result.warnings[0]}"
        self._completion_message = (message, bool(result.failed_files))
        self.snapshot = None
        self.preview = None
        self._snapshot_action = "scan"
        self.refresh_snapshot(identify=False)

    def _open_backups(self) -> None:
        if self._backup_worker is None:
            self._set_status("Loading backups…")
            self._backup_worker = self._load_backups()

    @work(thread=True, exclusive=True, group="library-backups", exit_on_error=False)
    def _load_backups(self) -> BackupOutcome:
        try:
            return BackupOutcome(self._backup_provider())
        except Exception as exc:
            return BackupOutcome(error=str(exc) or type(exc).__name__)

    def _apply_backups(self, outcome: BackupOutcome) -> None:
        self._backup_worker = None
        if outcome.error:
            self._set_status(f"Backups unavailable: {outcome.error}", error=True)
            return
        self.app.push_screen(BackupBrowser(outcome.records), self._backup_selected)

    def _backup_selected(self, record: BackupRecord | None) -> None:
        self._backup_worker = None
        if record is not None:
            self.app.push_screen(RestoreDialog(record), self._restore_confirmed)

    def _restore_confirmed(self, record: BackupRecord | None) -> None:
        if record is None:
            self._set_status("Restore cancelled. No files were changed.")
            return
        self._set_status("Restoring backup…")
        self._restore_lrc_note = _lrc_note(record)
        self._restore_worker = self._restore(record)

    @work(thread=True, exclusive=True, group="library-restore", exit_on_error=False)
    def _restore(self, record: BackupRecord) -> tuple[int | None, str | None]:
        try:
            return self._restore_provider(record.path, Path(self.settings.music_dir)), None
        except Exception as exc:
            return None, str(exc) or type(exc).__name__

    def _apply_restore(self, count: int | None, error: str | None) -> None:
        self._restore_worker = None
        if error is not None or count is None:
            self._set_status(f"Restore failed safely: {error or 'Unknown error'}", error=True)
            return
        self._completion_message = (
            f"Restored {count} audio file{'s' if count != 1 else ''}{self._restore_lrc_note}.",
            False,
        )
        self.snapshot = None
        self._snapshot_action = "scan"
        self.refresh_snapshot(identify=False)

    def _check_rmpc(self) -> None:
        if self._rmpc_worker is None:
            self._set_status("Checking rmpc integration…")
            self._rmpc_worker = self._load_rmpc()

    @work(thread=True, exclusive=True, group="library-rmpc", exit_on_error=False)
    def _load_rmpc(self) -> tuple[SettingsSnapshot | None, str | None]:
        try: return self._rmpc_status_provider(self.settings), None
        except Exception as exc: return None, str(exc) or type(exc).__name__

    def _rmpc_dialog_closed(self, snapshot: SettingsSnapshot | None) -> None:
        self._rmpc_worker = None
        if snapshot is None:
            self._set_status("rmpc check complete. No configuration was changed.")
            return
        self._set_status("Setting up rmpc…")
        self._rmpc_setup_worker = self._setup_rmpc(snapshot)

    @work(thread=True, exclusive=True, group="library-rmpc-setup", exit_on_error=False)
    def _setup_rmpc(self, snapshot: SettingsSnapshot) -> tuple[Path | None, str | None]:
        try: return self._rmpc_setup_provider(snapshot.rmpc.config_path, Path(self.settings.music_dir)), None
        except Exception as exc: return None, str(exc) or type(exc).__name__

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self.set_class(event.size.width < 110, "-library-narrow")
        self.set_class(event.size.height <= 30, "-library-compact")
        if self.filtered_tracks:
            self.call_after_refresh(self._scroll_selection_into_view)


def _attention(track: LibraryTrack) -> str:
    """Row marker: "!" for an error, "~" for something worth a look, else " "."""

    verification = (track.verification_error or "").casefold()
    if track.state_status is LibraryStateStatus.INVALID or (
        verification
        and not verification.startswith("no embedded ")
        and verification != "no managed lyrics frame"
    ):
        return "!"
    if track.match_status is LibraryMatchStatus.UNMATCHED:
        return "~"
    if not track.fully_covered and (
        track.lyric_status is LibraryLyricStatus.NONE
        or track.state_status in {LibraryStateStatus.NEW, LibraryStateStatus.CHANGED}
    ):
        return "~"
    return " "


def _matches_filter(track: LibraryTrack, selected: LibraryFilter) -> bool:
    return {
        LibraryFilter.ALL: True,
        LibraryFilter.MATCHED: track.match_status is LibraryMatchStatus.MATCHED,
        LibraryFilter.UNMATCHED: track.match_status is LibraryMatchStatus.UNMATCHED,
        LibraryFilter.SYNCED: track.lyric_status is LibraryLyricStatus.SYNCED,
        LibraryFilter.PLAIN: track.lyric_status is LibraryLyricStatus.PLAIN,
        LibraryFilter.NO_LYRICS: track.lyric_status is LibraryLyricStatus.NONE,
        LibraryFilter.ATTENTION: track.needs_attention,
    }[selected]


def _match_label(track: LibraryTrack) -> str:
    return "Matched" if track.match_status is LibraryMatchStatus.MATCHED else "Needs choice"


def _lyric_label(status: LibraryLyricStatus) -> str:
    return {
        LibraryLyricStatus.SYNCED: "Synced lyrics",
        LibraryLyricStatus.PLAIN: "Plain lyrics",
        LibraryLyricStatus.NONE: "Missing lyrics",
    }[status]


def _lrc_label(status: LibraryLrcStatus) -> str:
    return {
        LibraryLrcStatus.PRESENT: "Present",
        LibraryLrcStatus.MISSING: "Missing",
        LibraryLrcStatus.INVALID: "Invalid",
        LibraryLrcStatus.NONE: "None",
    }[status]


def _state_label(status: LibraryStateStatus) -> str:
    return {
        LibraryStateStatus.CURRENT: "Current",
        LibraryStateStatus.NEW: "New",
        LibraryStateStatus.CHANGED: "Changed",
        LibraryStateStatus.INVALID: "Invalid",
    }[status]


def _coverage_label(track: LibraryTrack) -> str:
    if track.fully_covered:
        return "Fully covered"
    if track.lyric_status is LibraryLyricStatus.NONE:
        return "No managed lyrics"
    if track.lrc_status in {LibraryLrcStatus.MISSING, LibraryLrcStatus.INVALID}:
        return "Synced LRC needs attention"
    if track.lyric_status is LibraryLyricStatus.PLAIN:
        return "Plain lyrics only"
    return "Needs attention" if track.needs_attention else "Lyrics present"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "Unavailable"
    minutes, remainder = divmod(max(0, int(round(seconds))), 60)
    return f"{minutes}:{remainder:02d}"


def _lyrics_timestamp(milliseconds: int | None) -> str:
    if milliseconds is None:
        return ""
    minutes, remainder = divmod(max(0, milliseconds), 60_000)
    seconds = remainder // 1_000
    return f"{minutes:02d}:{seconds:02d}"


def _track_preview_text(plan: LibrarySyncPlan | None, path: Path) -> str:
    if plan is None:
        return "  Not generated. Press l for this song or m for the library."
    track = next((item for item in plan.tracks if item.path == path), None)
    if track is None:
        return "  Track was not present in the latest preview."
    outcome = {
        MatchOutcome.UNCHANGED: "Already current",
        MatchOutcome.MATCHED: "Would update lyrics",
        MatchOutcome.UNRESOLVED: "Would remain unmatched",
        MatchOutcome.NO_LYRICS: "Matched, but no lyrics are available",
        MatchOutcome.FAILED: "Preview failed",
    }[track.outcome]
    lyric = {
        SyncLyricType.SYNCED: "Synced lyrics",
        SyncLyricType.PLAIN: "Plain lyrics",
        SyncLyricType.NONE: "No lyric change",
    }[track.lyric_type]
    candidate = str((track.candidate or {}).get("name") or "").strip()
    text = f"  {outcome} · {lyric}"
    if candidate:
        text += f" · {candidate}"
    if track.lrc_path is not None:
        text += f" · LRC {track.lrc_path}"
    if track.error:
        text += f" · {track.error}"
    return text
