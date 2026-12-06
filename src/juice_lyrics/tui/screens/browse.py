from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from math import ceil
from typing import Any

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Grid, Vertical, VerticalScroll
from textual.events import Click, Key, Resize, ScreenResume
from textual.geometry import Region
from textual.message import Message
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Select, Static
from textual.worker import Worker, WorkerState

from ...services.catalogue import (
    CatalogueFilterMetadata,
    CataloguePage,
    CatalogueSearchResult,
    LyricAvailability,
    SongDetails,
    matched_alternate_title,
)
from ...services.download_queue import (
    QueueAddPlan,
    QueueAddResult,
    QueueAddStatus,
    QueueBatchAddItemStatus,
    QueueBatchAddPlan,
    QueueBatchAddResult,
    QueueBatchAddStatus,
)
from ...services.session_media import SessionAssetKind, SongSessionMedia
from .base import HubScreen
from .cover import CoverArtDialog, CoverArtProvider

SearchProvider = Callable[..., CataloguePage | tuple[CatalogueSearchResult, ...]]
DetailsProvider = Callable[..., SongDetails | None]
FiltersProvider = Callable[..., CatalogueFilterMetadata]
QueuePlanResult = QueueAddResult | QueueBatchAddResult
QueuePlan = QueueAddPlan | QueueBatchAddPlan
QueuePlanProvider = Callable[..., QueuePlanResult]
QueueAddProvider = Callable[[QueuePlan], QueuePlanResult]
SessionMediaProvider = Callable[[Any, CatalogueSearchResult], SongSessionMedia]
SessionPlanProvider = Callable[..., QueueBatchAddResult]
_PREVIEW_LINES = 6
_PAGE_SIZE = 50
_SEARCH_MODES = (("Titles", "title"), ("Lyrics", "lyrics"))
_QUERY_PLACEHOLDERS = {
    "title": "Song title or alternate title",
    "lyrics": "A lyric line you remember",
}


class BrowseInput(Input):
    """Filter input that preserves the shell's global numeric navigation."""

    def on_key(self, event: Key) -> None:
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


class BrowseSelect(Select[str]):
    """Catalogue selector that preserves global section shortcuts."""

    def on_key(self, event: Key) -> None:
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


class PaginationControl(Static):
    """Non-focusable terminal-native previous/next page control."""

    can_focus = False

    class Activated(Message):
        def __init__(self, item: PaginationControl) -> None:
            self.item = item
            super().__init__()

    def __init__(self, label: str, direction: int, *, id: str) -> None:
        super().__init__(label, id=id, markup=False)
        self.label = label
        self.direction = direction
        self.available = False

    def set_available(self, available: bool) -> None:
        self.available = available
        self.set_class(available, "-available")
        self.set_class(not available, "-unavailable")
        self.update(Text(f"[{self.label}]"))

    def on_click(self, event: Click) -> None:
        if self.available:
            self.post_message(self.Activated(self))


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    category: str | None
    era: str | None
    page: int
    refresh: bool
    lyrics: bool = False


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    request: SearchRequest
    page: CataloguePage | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class DetailsOutcome:
    result: CatalogueSearchResult
    details: SongDetails | None = None
    error: str | None = None
    session: SongSessionMedia | None = None
    session_error: str | None = None


@dataclass(frozen=True, slots=True)
class FiltersOutcome:
    metadata: CatalogueFilterMetadata | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class QueuePlanOutcome:
    selections: tuple[CatalogueSearchResult, ...]
    result: QueuePlanResult | None = None
    marked: bool = False
    error: str | None = None
    session_kind: SessionAssetKind | None = None


class QueueDialogAction(Static):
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


class AddToQueueDialog(ModalScreen[QueuePlanResult | None]):
    """Explicit, cancel-first confirmation for one or more queue additions."""

    def __init__(self, plan: QueuePlan, creator: QueueAddProvider, *, batch: bool = False) -> None:
        super().__init__()
        self.plan = plan
        self._batch = batch
        self._creator = creator
        self._choice = "cancel"
        self._creating = False
        self._created_result: QueuePlanResult | None = None
        self._worker: Worker[QueuePlanResult] | None = None

    @property
    def _is_batch(self) -> bool:
        return self._batch

    @property
    def _add_label(self) -> str:
        return "Add selected" if self._is_batch else "Add to queue"

    def compose(self) -> ComposeResult:
        with Container(id="queue-confirm-dialog"):
            if self._is_batch and isinstance(self.plan, QueueBatchAddPlan):
                count = self.plan.selected_count
                title = f"Add {count} selected song{'s' if count != 1 else ''} to Downloads"
            else:
                title = "Add to download queue"
            yield Static(title, id="queue-confirm-title")
            yield Static(self._body_text(), id="queue-confirm-body", markup=False)
            yield Static("Choose an action.", id="queue-confirm-status", markup=False)
            with Grid(id="queue-confirm-actions"):
                yield QueueDialogAction(self._add_label, "confirm", id="queue-confirm-add")
                yield QueueDialogAction("Cancel", "cancel", id="queue-confirm-cancel")

    def _body_text(self) -> str:
        if not self._is_batch:
            planned = self.plan.items[0] if isinstance(self.plan, QueueAddPlan) else self.plan.eligible[0]
            item = planned.item
            return f"Add this song to Downloads?\n\n{item.title}\n\nThis does not start downloading."
        preview = [item.title for item in self.plan.items[:3]]
        if self.plan.selected_count > len(preview):
            preview.append(f"…and {self.plan.selected_count - len(preview)} more")
        queued = self.plan.count(QueueBatchAddItemStatus.ALREADY_QUEUED)
        unavailable = self.plan.count(QueueBatchAddItemStatus.UNAVAILABLE) + self.plan.count(QueueBatchAddItemStatus.STALE)
        local = self.plan.count(QueueBatchAddItemStatus.ALREADY_DOWNLOADED)
        invalid = self.plan.count(QueueBatchAddItemStatus.INVALID)
        count = self.plan.eligible_count
        lines = [f"Add {count} song{'s' if count != 1 else ''} to Downloads?"]
        skipped = queued + unavailable + invalid + local
        if skipped:
            lines.extend(("", f"{skipped} selected song{'s' if skipped != 1 else ''} will be skipped."))
        if preview:
            lines.extend(("", *preview))
        lines.extend(("", "This does not start downloading."))
        return "\n".join(lines)

    def on_mount(self) -> None:
        self._render_choice()
        self.query_one("#queue-confirm-cancel", QueueDialogAction).focus()

    def _render_choice(self) -> None:
        if self._created_result is not None:
            self.query_one("#queue-confirm-add", Static).update("[v View Downloads]")
            self.query_one("#queue-confirm-cancel", Static).update("[Enter Close]")
            return
        add = f"[{self._add_label}]" if self._choice == "confirm" else self._add_label
        cancel = "[Cancel]" if self._choice == "cancel" else "Cancel"
        self.query_one("#queue-confirm-add", Static).update(add)
        self.query_one("#queue-confirm-cancel", Static).update(cancel)

    def on_queue_dialog_action_activated(self, event: QueueDialogAction.Activated) -> None:
        if self._created_result is not None:
            if event.action == "confirm":
                self._view_downloads()
            else:
                self.dismiss(self._created_result)
            return
        self._choice = event.action
        self._render_choice()
        self._activate_choice()

    def on_key(self, event: Key) -> None:
        if self._creating:
            event.prevent_default()
            event.stop()
            return
        if self._created_result is not None:
            if event.key == "v":
                self._view_downloads()
            elif event.key in {"enter", "escape"}:
                self.dismiss(self._created_result)
            else:
                return
        elif event.key in {"escape", "n"}:
            self.dismiss(None)
        elif event.key == "y":
            self._choice = "confirm"
            self._render_choice()
            self._activate_choice()
        elif event.key in {"left", "right", "tab", "shift+tab"}:
            self._choice = "confirm" if self._choice == "cancel" else "cancel"
            self._render_choice()
            self.query_one(
                "#queue-confirm-add" if self._choice == "confirm" else "#queue-confirm-cancel",
                QueueDialogAction,
            ).focus()
        elif event.key == "enter":
            self._activate_choice()
        else:
            return
        event.prevent_default()
        event.stop()

    def _activate_choice(self) -> None:
        if self._choice == "cancel":
            self.dismiss(None)
            return
        if self._creating:
            return
        self._creating = True
        self.query_one("#queue-confirm-status", Static).update("Adding to queue…")
        self._worker = self._create_queue_item()

    @work(thread=True, exclusive=True, group="queue-add", exit_on_error=False)
    def _create_queue_item(self) -> QueuePlanResult:
        try:
            return self._creator(self.plan)
        except Exception as exc:
            if isinstance(self.plan, QueueBatchAddPlan):
                return QueueBatchAddResult(QueueBatchAddStatus.SAVE_FAILED, f"Unable to save Downloads: {exc}", plan=self.plan)
            return QueueAddResult(QueueAddStatus.SAVE_FAILED, f"Unable to save the queue: {exc}")

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._worker:
            return
        if event.state is WorkerState.SUCCESS:
            result = event.worker.result
        elif event.state is WorkerState.ERROR:
            result = (
                QueueBatchAddResult(QueueBatchAddStatus.SAVE_FAILED, "Unable to save Downloads.", plan=self.plan)
                if isinstance(self.plan, QueueBatchAddPlan)
                else QueueAddResult(QueueAddStatus.SAVE_FAILED, "Unable to save the queue.")
            )
        else:
            return
        self._creating = False
        if result.status in {QueueAddStatus.ADDED, QueueBatchAddStatus.ADDED}:
            self._created_result = result
            invalidate = getattr(self.app, "invalidate_download_queue", None)
            if callable(invalidate):
                invalidate()
            self.query_one("#queue-confirm-status", Static).update(
                f"{result.message} Nothing has started."
            )
            self._render_choice()
        else:
            self._choice = "cancel"
            self.query_one("#queue-confirm-status", Static).update(result.message)
            self._render_choice()

    def _view_downloads(self) -> None:
        result = self._created_result
        self.dismiss(result)
        if result is not None:
            self.app.call_after_refresh(self.app.action_show_section, "downloads")


class BrowseScreen(HubScreen):
    """Interactive, read-only catalogue search and song-details screen."""

    BINDINGS = [Binding("/", "focus_search", "Search", show=False)]

    def __init__(
        self,
        settings: Any,
        *,
        search_provider: SearchProvider,
        details_provider: DetailsProvider,
        filters_provider: FiltersProvider,
        queue_plan_provider: QueuePlanProvider,
        queue_add_provider: QueueAddProvider,
        session_media_provider: SessionMediaProvider | None = None,
        session_plan_provider: SessionPlanProvider | None = None,
        cover_art_provider: CoverArtProvider | None = None,
    ) -> None:
        super().__init__("browse", "Browse")
        self._cover_art_provider = cover_art_provider
        self.settings = settings
        self._search_provider = search_provider
        self._details_provider = details_provider
        self._filters_provider = filters_provider
        self._queue_plan_provider = queue_plan_provider
        self._queue_add_provider = queue_add_provider
        self._session_media_provider = session_media_provider
        self._session_plan_provider = session_plan_provider
        self.results: tuple[CatalogueSearchResult, ...] = ()
        self.current_page: CataloguePage | None = None
        self.selected_index = 0
        self.last_request: SearchRequest | None = None
        self._search_worker: Worker[SearchOutcome] | None = None
        self._details_worker: Worker[DetailsOutcome] | None = None
        self._filters_worker: Worker[FiltersOutcome] | None = None
        self._queue_plan_worker: Worker[QueuePlanOutcome] | None = None
        self._queue_add_worker: Worker[QueuePlanResult] | None = None
        self._applying_filters = False
        self.marked: dict[str, CatalogueSearchResult] = {}
        self._marked_pages: dict[str, int] = {}
        self._pending_add_ids: tuple[str, ...] = ()
        self._selection_notice: str | None = None

    def compose_content(self) -> Iterable[Widget]:
        with Grid(id="browse-controls"):
            with Vertical(classes="browse-filter"):
                yield Static("Search", classes="filter-label")
                yield BrowseInput(placeholder=_QUERY_PLACEHOLDERS["title"], id="browse-query")
            with Vertical(classes="browse-filter"):
                yield Static("Search in", classes="filter-label")
                yield BrowseSelect(list(_SEARCH_MODES), allow_blank=False, value="title", id="browse-mode")
            with Vertical(classes="browse-filter"):
                yield Static("Category", classes="filter-label")
                yield BrowseSelect([("Loading…", "")], allow_blank=False, id="browse-category", disabled=True)
            with Vertical(classes="browse-filter"):
                yield Static("Era", classes="filter-label")
                yield BrowseSelect([("Loading…", "")], allow_blank=False, id="browse-era", disabled=True)
        yield Static("Enter a title or choose at least one filter.", id="browse-status", markup=False)
        with Grid(id="browse-main"):
            with Container(classes="browse-panel", id="browse-results-panel"):
                yield Static("Results · 0 loaded", classes="panel-title", id="browse-results-title")
                with VerticalScroll(id="browse-results-scroll"):
                    yield Static("No search yet.", id="browse-results", markup=False)
            with Container(classes="browse-panel", id="browse-details-panel"):
                yield Static("Details", classes="panel-title")
                with VerticalScroll(id="browse-details-scroll"):
                    yield Static("Select a result to inspect it.", id="browse-details", markup=False)
        with Grid(id="browse-pagination"):
            yield PaginationControl("p Previous", -1, id="browse-previous")
            yield Static("No catalogue page loaded", id="browse-page-position", markup=False)
            yield PaginationControl("n Next", 1, id="browse-next")
        yield Static("↑↓ Move · Enter Details · Space Mark · a Add · ? Help", id="browse-shortcuts", markup=False)

    def action_focus_search(self) -> None:
        self.query_one("#browse-query", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.submit_search(refresh=False)
        self.set_focus(None)

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "browse-mode":
            self.query_one("#browse-query", Input).placeholder = _QUERY_PLACEHOLDERS[self._search_mode()]
            if not self.query_one("#browse-query", Input).value.strip():
                return
        if not self._applying_filters and not event.select.disabled:
            self.submit_search(refresh=False)

    def _search_mode(self) -> str:
        value = self.query_one("#browse-mode", Select).value
        return value if value in _QUERY_PLACEHOLDERS else "title"

    def on_screen_resume(self, event: ScreenResume) -> None:
        if self._filters_worker is None:
            self._filters_worker = self._load_filters()
        self.call_after_refresh(self.set_focus, None)
        self._update_shortcuts()

    def submit_search(self, *, refresh: bool) -> None:
        query = self.query_one("#browse-query", Input).value.strip()
        category = _select_value(self.query_one("#browse-category", Select))
        era = _select_value(self.query_one("#browse-era", Select))
        lyrics = self._search_mode() == "lyrics"
        if lyrics and not query:
            self._set_status("Type a lyric line to search lyrics.", error=True)
            return
        if not query and not category and not era:
            self._set_status("Enter a title or choose at least one filter.", error=True)
            return

        request = SearchRequest(query, category, era, 1, refresh, lyrics)
        self._start_search(request)

    def _start_search(self, request: SearchRequest) -> None:
        changed = self.last_request is not None and self._logical_search(self.last_request) != self._logical_search(request)
        cleared = len(self.marked) if changed else 0
        if changed:
            self.marked.clear()
            self._marked_pages.clear()
            if cleared:
                self._selection_notice = "Selection cleared because the search changed"
        self.last_request = request
        self.set_focus(None)
        self.results = ()
        self.current_page = None
        self.selected_index = 0
        self.query_one("#browse-results", Static).update("Searching…")
        self.query_one("#browse-results-title", Static).update("Results · loading")
        self.query_one("#browse-details", Static).update("Waiting for results…")
        self.query_one("#browse-results-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
        self._update_pagination(None, loading_page=request.page)
        prefix = f"{self._selection_notice} · " if self._selection_notice else ""
        self._set_status(prefix + self._loading_status(request))
        self._update_shortcuts()
        self._search_worker = self._run_search(request)

    @staticmethod
    def _logical_search(request: SearchRequest) -> tuple[str, str | None, str | None, bool]:
        return request.query, request.category, request.era, request.lyrics

    def refresh_snapshot(self) -> None:
        if self.last_request is None:
            self.submit_search(refresh=True)
            return
        self.query_one("#browse-query", Input).value = self.last_request.query
        self.query_one("#browse-category", Select).value = self.last_request.category or ""
        self.query_one("#browse-era", Select).value = self.last_request.era or ""
        self.query_one("#browse-mode", Select).value = "lyrics" if self.last_request.lyrics else "title"
        self._start_search(replace(self.last_request, refresh=True))

    @work(thread=True, exclusive=True, group="catalogue-filters", exit_on_error=False)
    def _load_filters(self) -> FiltersOutcome:
        try:
            return FiltersOutcome(self._filters_provider(self.settings, refresh=False))
        except Exception as exc:
            return FiltersOutcome(error=str(exc) or type(exc).__name__)

    @work(thread=True, exclusive=True, group="catalogue-search", exit_on_error=False)
    def _run_search(self, request: SearchRequest) -> SearchOutcome:
        options: dict[str, Any] = {
            "category": request.category,
            "era": request.era,
            "page": request.page,
            "page_size": _PAGE_SIZE,
            "refresh": request.refresh,
        }
        if request.lyrics:
            options["lyrics"] = True
        try:
            results = self._search_provider(self.settings, request.query, **options)
            if isinstance(results, CataloguePage):
                page = results
            else:
                normalized = tuple(results)
                page = CataloguePage(normalized, request.page, _PAGE_SIZE, len(normalized), None, None)
            return SearchOutcome(request, page)
        except Exception as exc:
            return SearchOutcome(request, error=str(exc) or type(exc).__name__)

    @work(thread=True, exclusive=True, group="catalogue-details", exit_on_error=False)
    def _run_details(self, result: CatalogueSearchResult) -> DetailsOutcome:
        request = self.last_request
        if request is None:
            return DetailsOutcome(result, error="Search context is unavailable")
        if result.song_id is None:
            return DetailsOutcome(result, error="This result has no stable song ID")
        try:
            details = self._details_provider(
                self.settings,
                result.song_id,
                selection_index=result.selection_index,
            )
        except Exception as exc:
            return DetailsOutcome(result, error=str(exc) or type(exc).__name__)
        session: SongSessionMedia | None = None
        session_error: str | None = None
        if self._session_media_provider is not None:
            try:
                session = self._session_media_provider(self.settings, result)
            except Exception as exc:
                session_error = str(exc) or type(exc).__name__
        return DetailsOutcome(result, details, session=session, session_error=session_error)

    @work(thread=True, exclusive=True, group="queue-plan", exit_on_error=False)
    def _plan_queue_add(
        self,
        selections: tuple[CatalogueSearchResult, ...],
        marked: bool,
        session_kind: SessionAssetKind | None = None,
    ) -> QueuePlanOutcome:
        try:
            if session_kind is not None and self._session_plan_provider is not None:
                result = self._session_plan_provider(self.settings, selections, session_kind)
            else:
                result = self._plan_media_or_session_edit(selections)
            return QueuePlanOutcome(selections, result, marked, session_kind=session_kind)
        except Exception as exc:
            return QueuePlanOutcome(selections, marked=marked, error=str(exc) or type(exc).__name__, session_kind=session_kind)

    def _plan_media_or_session_edit(self, selections: tuple[CatalogueSearchResult, ...]) -> QueuePlanResult:
        """Plan an ``a`` press: songs with media download normally, songs without
        media fall back to their session edit so no extra key press is needed."""

        if self._session_plan_provider is None:
            return self._queue_plan_provider(self.settings, selections)
        media = tuple(selection for selection in selections if selection.downloadable and selection.media_path)
        sessions = tuple(selection for selection in selections if not (selection.downloadable and selection.media_path))
        if not sessions:
            return self._queue_plan_provider(self.settings, selections)
        session_result = self._session_plan_provider(self.settings, sessions, SessionAssetKind.EDIT)
        if not media:
            return session_result
        media_result = self._queue_plan_provider(self.settings, media)
        if not isinstance(media_result, QueueBatchAddResult) or media_result.plan is None:
            return media_result
        if session_result.plan is None:
            return media_result if media_result.plan.eligible else session_result
        plan = QueueBatchAddPlan(media_result.plan.items + session_result.plan.items)
        if plan.eligible:
            return QueueBatchAddResult(QueueBatchAddStatus.READY, "Ready to add selected songs.", plan=plan)
        reasons = sorted({item.message for item in plan.items}) or ["Nothing to add."]
        return QueueBatchAddResult(QueueBatchAddStatus.NOTHING_TO_ADD, " · ".join(reasons), plan=plan)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is self._filters_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_filters(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._apply_filters(FiltersOutcome(error="Filter options could not be loaded"))
        elif event.worker is self._search_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_search(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._apply_search(SearchOutcome(
                    self.last_request or SearchRequest("", None, None, 1, False),
                    error="Search stopped unexpectedly",
                ))
        elif event.worker is self._details_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_details(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self.query_one("#browse-details", Static).update("Unable to load song details.")
        elif event.worker is self._queue_plan_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_queue_plan(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._set_status("Unable to check the download queue.", error=True)
        elif event.worker is self._queue_add_worker:
            if event.state is WorkerState.SUCCESS:
                self._queue_add_worker = None
                self._queue_add_completed(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._queue_add_worker = None
                self._set_status("Unable to add songs to Downloads.", error=True)

    def _apply_queue_plan(self, outcome: QueuePlanOutcome) -> None:
        if self.app.screen is not self:
            return
        if not outcome.marked and (
            not self.results or not outcome.selections or self.results[self.selected_index] != outcome.selections[0]
        ):
            key = {SessionAssetKind.EDIT: "s", SessionAssetKind.FILES: "S"}.get(outcome.session_kind, "a")  # type: ignore[arg-type]
            self._set_status(f"Selection changed; press {key} again to add the current song.", error=True)
            return
        if outcome.error or outcome.result is None:
            self._set_status(f"Unable to check the queue: {outcome.error or 'Unknown error'}", error=True)
            return
        ready = outcome.result.status in {QueueAddStatus.READY, QueueBatchAddStatus.READY}
        if not ready or outcome.result.plan is None:
            self._set_status(outcome.result.message, error=True)
            return
        if (outcome.marked or outcome.session_kind is not None) and len(outcome.selections) > 1 and not isinstance(outcome.result.plan, QueueBatchAddPlan):
            self._set_status("The queue provider cannot safely add several selected songs.", error=True)
            return
        if self._queue_add_worker is not None:
            self._set_status("Songs are already being added to Downloads.")
            return
        self._pending_add_ids = tuple(
            str(selection.song_id) for selection in outcome.selections if selection.song_id is not None
        )
        self._set_status("Adding to Downloads…")
        self._queue_add_worker = self._create_queue_item(outcome.result.plan)

    @work(thread=True, exclusive=True, group="queue-add", exit_on_error=False)
    def _create_queue_item(self, plan: QueuePlan) -> QueuePlanResult:
        return self._queue_add_provider(plan)

    def _queue_add_completed(self, result: QueuePlanResult) -> None:
        if result.status in {QueueAddStatus.ADDED, QueueBatchAddStatus.ADDED}:
            for song_id in self._pending_add_ids:
                self.marked.pop(song_id, None)
                self._marked_pages.pop(song_id, None)
            self._set_status(f"{result.message} It has not started. Press 4 to view Downloads.")
            invalidate = getattr(self.app, "invalidate_download_queue", None)
            if callable(invalidate):
                invalidate()
            self._render_results()
            self._update_shortcuts()
        else:
            self._set_status(result.message, error=True)
        self._pending_add_ids = ()

    def _apply_search(self, outcome: SearchOutcome) -> None:
        if outcome.error:
            self.results = ()
            self.current_page = None
            self.query_one("#browse-results", Static).update("Search unavailable.")
            self.query_one("#browse-results-title", Static).update("Results · unavailable")
            self.query_one("#browse-details", Static).update("No song selected.")
            self._update_pagination(None)
            self._set_status(f"Search failed: {outcome.error}", error=True)
            return

        page = outcome.page or CataloguePage((), outcome.request.page, _PAGE_SIZE, 0, None, None)
        self.current_page = page
        self.results = page.results
        self.selected_index = 0
        visible = {
            key: result
            for result in self.results
            if (key := self._song_key(result)) is not None
        }
        for key, marked_page in tuple(self._marked_pages.items()):
            if marked_page != page.page:
                continue
            if key in visible:
                self.marked[key] = visible[key]
            elif key in self.marked:
                self.marked[key] = replace(self.marked[key], media_path=None, downloadable=False)
        self._update_results_title()
        self._update_pagination(page)
        if not self.results:
            self.query_one("#browse-results", Static).update("No catalogue results found.")
            if outcome.request.page > 1:
                self.query_one("#browse-details", Static).update("Return to the previous or first page.")
                self._set_status(f"Page {outcome.request.page} is no longer available.", error=True)
            else:
                self.query_one("#browse-details", Static).update("Try another title or filter.")
                self._set_status(self._with_selection_notice(_empty_result_status(outcome.request)))
            return

        self._render_results()
        self._render_summary(self.results[0])
        self._set_status(self._with_selection_notice(self._result_status(outcome.request, page)))
        self._update_shortcuts()
        self.call_after_refresh(self._scroll_selection_into_view)

    def _apply_filters(self, outcome: FiltersOutcome) -> None:
        category = self.query_one("#browse-category", Select)
        era = self.query_one("#browse-era", Select)
        if outcome.error or outcome.metadata is None:
            category.set_options([("Unavailable", "")])
            era.set_options([("Unavailable", "")])
            category.disabled = era.disabled = True
            self._set_status(f"Filter metadata unavailable: {outcome.error or 'Unknown error'}. Title search remains available.", error=True)
            return
        self._applying_filters = True
        category.set_options([("All", ""), *((item.label, item.value) for item in outcome.metadata.categories)])
        era.set_options([("All", ""), *((item.label, item.value) for item in outcome.metadata.eras)])
        category.value = era.value = ""
        self._applying_filters = False
        category.disabled = era.disabled = False
        if self.last_request is None:
            self._set_status("Enter an optional title or choose filters, then press / and Enter.")

    def _apply_details(self, outcome: DetailsOutcome) -> None:
        if not self.results or self.results[self.selected_index] != outcome.result:
            return
        if outcome.error:
            self.query_one("#browse-details", Static).update(f"Unable to load details: {outcome.error}")
        elif outcome.details is None:
            self.query_one("#browse-details", Static).update("No additional details are available.")
        else:
            text = self._details_text(outcome.details)
            session = _session_text(outcome.session, outcome.session_error)
            if session:
                text = f"{text}\n\n{session}"
            self.query_one("#browse-details", Static).update(text)

    def on_key(self, event: Key) -> None:
        if any(select.expanded for select in self.query(Select)):
            return
        if isinstance(self.app.focused, (Input, Select)):
            return
        if event.key in ("down", "j"):
            self._move_selection(1)
        elif event.key in ("up", "k"):
            self._move_selection(-1)
        elif event.key == "enter":
            self._load_selected_details()
        elif event.key == "a":
            self._add_selected_to_queue()
        elif event.key == "s":
            self._add_selected_to_queue(SessionAssetKind.EDIT)
        elif event.key in {"S", "shift+s"}:
            self._add_selected_to_queue(SessionAssetKind.FILES)
        elif event.key == "c":
            self._show_cover_art()
        elif event.key == "space":
            self._toggle_mark()
        elif event.key in {"M", "shift+m"}:
            self._toggle_page_marks()
        elif event.key == "u":
            self._clear_marks()
        elif event.key == "n":
            self._change_page(next_page=True)
        elif event.key == "p":
            self._change_page(next_page=False)
        elif event.key == "pagedown":
            self._move_viewport(1)
        elif event.key == "pageup":
            self._move_viewport(-1)
        elif event.key == "home":
            self._select_index(0)
        elif event.key == "end":
            self._select_index(len(self.results) - 1)
        else:
            return
        event.prevent_default()
        event.stop()

    def _add_selected_to_queue(self, session_kind: SessionAssetKind | None = None) -> None:
        if (self._queue_plan_worker is not None and not self._queue_plan_worker.is_finished) or self._queue_add_worker is not None:
            self._set_status("Songs are already being added to Downloads.")
            return
        if self.marked:
            selections = tuple(self.marked.values())
            marked = True
        elif self.results:
            selections = (self.results[self.selected_index],)
            marked = False
        else:
            self._set_status("Select a downloadable song first.", error=True)
            return
        if session_kind is not None:
            if self._session_plan_provider is None:
                self._set_status("Session downloads are not available.", error=True)
                return
            noun = session_kind.label.lower()
            self._set_status(
                f"Looking up the {noun} on the site…"
                if len(selections) == 1
                else f"Looking up {noun} for {len(selections)} selected songs…"
            )
            self._queue_plan_worker = self._plan_queue_add(selections, marked, session_kind)
            return
        if not marked and not selections[0].downloadable:
            if self._session_plan_provider is None:
                self._set_status("Media unavailable; this song cannot be added to the queue.", error=True)
                return
            self._set_status("No main audio for this song; looking up its session edit on the site…")
            self._queue_plan_worker = self._plan_queue_add(selections, marked)
            return
        count = len(selections)
        self._set_status(
            "Checking destination and download queue…"
            if count == 1
            else f"Checking {count} selected songs and Downloads…"
        )
        self._queue_plan_worker = self._plan_queue_add(selections, marked)

    def _show_cover_art(self) -> None:
        if not self.results:
            self._set_status("Select a song first to see its cover art.", error=True)
            return
        if self._cover_art_provider is None:
            self._set_status("Cover art is not available here.", error=True)
            return
        result = self.results[self.selected_index]
        if not result.media_path:
            self._set_status("This song has no media file, so it has no cover art.", error=True)
            return
        self.app.push_screen(CoverArtDialog(
            self.settings,
            result.title or "Unknown title",
            result.media_path,
            self._cover_art_provider,
        ))

    @staticmethod
    def _song_key(result: CatalogueSearchResult) -> str | None:
        return str(result.song_id) if result.song_id is not None else None

    def _toggle_mark(self) -> None:
        if not self.results:
            return
        result = self.results[self.selected_index]
        key = self._song_key(result)
        if key is None or not result.downloadable:
            self._set_status("Media unavailable; this result cannot be marked.", error=True)
            return
        if key in self.marked:
            self.marked.pop(key)
            self._marked_pages.pop(key, None)
        else:
            self.marked[key] = result
            self._marked_pages[key] = self.current_page.page if self.current_page is not None else 1
        self._render_results()
        self._update_results_title()
        self._update_shortcuts()
        if self.current_page is not None and self.last_request is not None:
            self._set_status(self._result_status(self.last_request, self.current_page))

    def _toggle_page_marks(self) -> None:
        eligible = tuple(result for result in self.results if result.downloadable and self._song_key(result) is not None)
        if not eligible:
            self._set_status("No downloadable songs are visible on this page.", error=True)
            return
        all_marked = all(self._song_key(result) in self.marked for result in eligible)
        for result in eligible:
            key = self._song_key(result)
            if key is None:
                continue
            if all_marked:
                self.marked.pop(key, None)
                self._marked_pages.pop(key, None)
            else:
                self.marked[key] = result
                self._marked_pages[key] = self.current_page.page if self.current_page is not None else 1
        self._render_results()
        self._update_results_title()
        self._update_shortcuts()
        self._set_status(self._marked_label() if self.marked else "Selection cleared.")

    def _clear_marks(self) -> None:
        if not self.marked:
            self._set_status("No songs are marked.")
            return
        self.marked.clear()
        self._marked_pages.clear()
        self._render_results()
        self._update_results_title()
        self._update_shortcuts()
        self._set_status("Selection cleared.")

    def _change_page(self, *, next_page: bool) -> None:
        if self.current_page is None or self.last_request is None:
            return
        page = self.current_page.next_page if next_page else self.current_page.previous_page
        if page is None:
            self.notify("No next page." if next_page else "Already on the first page.")
            return
        self._start_search(replace(self.last_request, page=page, refresh=False))

    def on_pagination_control_activated(self, event: PaginationControl.Activated) -> None:
        self._change_page(next_page=event.item.direction > 0)

    def _move_selection(self, amount: int) -> None:
        if not self.results:
            return
        self._select_index(self.selected_index + amount)

    def _move_viewport(self, direction: int) -> None:
        scroll = self.query_one("#browse-results-scroll", VerticalScroll)
        row_height = 2 if "-narrow" in self.classes else 1
        visible_rows = max(1, scroll.size.height // row_height)
        self._select_index(self.selected_index + direction * max(1, visible_rows - 1))

    def _select_index(self, index: int) -> None:
        if not self.results:
            return
        self.selected_index = max(0, min(len(self.results) - 1, index))
        self._render_results()
        self._render_summary(self.results[self.selected_index])
        self._update_shortcuts()
        if self.last_request is not None and self.current_page is not None:
            self._set_status(self._result_status(self.last_request, self.current_page))
        self.call_after_refresh(self._scroll_selection_into_view)

    def _scroll_selection_into_view(self) -> None:
        if not self.results:
            return
        scroll = self.query_one("#browse-results-scroll", VerticalScroll)
        row_height = 2 if "-narrow" in self.classes else 1
        row_y = self.selected_index * row_height
        scroll.scroll_to_region(
            Region(0, row_y, max(1, scroll.virtual_size.width), row_height),
            animate=False,
            immediate=True,
            x_axis=False,
        )

    def _load_selected_details(self) -> None:
        if not self.results:
            return
        result = self.results[self.selected_index]
        self.query_one("#browse-details", Static).update("Loading full details…")
        self._details_worker = self._run_details(result)

    def _render_results(self) -> None:
        narrow = "-narrow" in self.classes
        # The title column grows on wide terminals so "Title (aka Alternate)" fits.
        panel_width = self.query_one("#browse-results-scroll", VerticalScroll).size.width
        title_width = max(26, min(64, panel_width - 62))
        lines: list[str] = []
        for index, result in enumerate(self.results):
            marker = ">" if index == self.selected_index else " "
            song_key = self._song_key(result)
            marked = (
                "[x]" if song_key is not None and song_key in self.marked else "[ ]"
            ) if self.marked else ""
            title = self._display_title(result)
            era = result.era or "Unknown era"
            category = result.category or "Unknown category"
            lyrics = _lyrics_label(result.lyrics)
            available = "Available" if result.downloadable else "Unavailable"
            if narrow:
                suffix = f" {marked}" if marked else ""
                lines.extend((f"{marker} {title}{suffix}", f"    {era} · {category} · {lyrics} · {available}"))
            else:
                length = result.length or "?"
                shown = title if len(title) <= title_width else title[: title_width - 1] + "…"
                lines.append(
                    f"{marker} {shown:{title_width}}{f' {marked}' if marked else '    '} {era[:10]:10} {category[:12]:12} "
                    f"{length[:7]:7} {lyrics:6} {available}"
                )
        self.query_one("#browse-results", Static).update(
            Text("\n".join(lines), no_wrap=True, overflow="ellipsis")
        )

    def _update_pagination(self, page: CataloguePage | None, *, loading_page: int | None = None) -> None:
        previous = self.query_one("#browse-previous", PaginationControl)
        next_control = self.query_one("#browse-next", PaginationControl)
        position = self.query_one("#browse-page-position", Static)
        if page is None:
            previous.set_available(False)
            next_control.set_available(False)
            position.update(
                f"Page {loading_page} · Loading…"
                if loading_page
                else "No catalogue page loaded"
            )
            return
        previous.set_available(page.previous_page is not None)
        next_control.set_available(page.next_page is not None)
        page_count = max(1, ceil(page.total_count / page.page_size))
        if page.results:
            position.update(
                f"Page {page.page} of {page_count} · "
                f"Results {page.range_start}–{page.range_end} of {page.total_count:,}"
            )
        else:
            position.update(f"Page {page.page} of {page_count} · No results")

    def _display_title(self, result: CatalogueSearchResult) -> str:
        title = result.title or "Unknown title"
        request = self.last_request
        if request is None or request.lyrics:
            return title
        alternate = matched_alternate_title(result, request.query)
        return f"{title} (aka {alternate})" if alternate else title

    def _render_summary(self, result: CatalogueSearchResult) -> None:
        artists = ", ".join(result.artists) or "Unknown"
        producers = ", ".join(result.producers) or "Unknown"
        path = result.media_path or "Unavailable"
        lyrics = _lyrics_label(result.lyrics)
        download = "Available" if result.downloadable else "Unavailable"
        lines = (
            result.title or "Unknown title",
            *_alternate_lines(result.alternate_titles),
            *_lyric_match_lines(result.lyric_match),
            "",
            f"ID             {result.song_id if result.song_id is not None else 'Unknown'}",
            f"Era            {result.era or 'Unknown'}",
            f"Category       {result.category or 'Unknown'}",
            f"Length         {result.length or 'Unknown'}",
            f"Artists        {artists}",
            f"Producers      {producers}",
            f"Lyrics         {lyrics}",
            f"Download       {download}",
            f"Path           {path}",
            "",
            "Press Enter for full details and lyric preview."
            + (" Press c for cover art." if result.media_path and self._cover_art_provider else ""),
            (
                f"Press a to add {len(self.marked)} selected song{'s' if len(self.marked) != 1 else ''} to Downloads."
                if self.marked
                else "Press a to add this song to Downloads."
            ) if result.downloadable else (
                "No main audio. Press a to add its session edit."
                if self._session_plan_provider is not None
                else "Media unavailable."
            ),
            "Press s for the session edit or S for session files (Enter shows what the site has)."
            if self._session_plan_provider is not None
            else "",
        )
        self.query_one("#browse-details", Static).update("\n".join(lines))

    def _details_text(self, details: SongDetails) -> str:
        lyrics = _lyrics_label(details.lyrics)
        preview = _lyric_preview(details)
        return "\n".join((
            details.title or "Unknown title",
            *_alternate_lines(details.alternate_titles),
            "",
            f"ID             {details.song_id if details.song_id is not None else 'Unknown'}",
            f"Era            {details.era or 'Unknown'}",
            f"Category       {details.category or 'Unknown'}",
            f"Length         {details.length or 'Unknown'}",
            f"Artists        {', '.join(details.artists) or 'Unknown'}",
            f"Producers      {', '.join(details.producers) or 'Unknown'}",
            f"Lyrics         {lyrics}",
            f"Download       {'Available' if details.downloadable else 'Unavailable'}",
            f"Path           {details.media_path or 'Unavailable'}",
            "",
            "Lyrics preview",
            preview,
        ))

    def _set_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#browse-status", Static)
        status.update(message)
        status.set_class(error, "-error")

    def _marked_label(self) -> str:
        count = len(self.marked)
        return f"{count} song{'s' if count != 1 else ''} marked"

    def _with_selection_notice(self, message: str) -> str:
        if self._selection_notice is None:
            return message
        notice = self._selection_notice
        self._selection_notice = None
        return f"{notice} · {message}"

    def _update_results_title(self) -> None:
        title = f"Results · {len(self.results)} loaded"
        if self.marked:
            title += f" · {self._marked_label()}"
        self.query_one("#browse-results-title", Static).update(title)

    def _update_shortcuts(self) -> None:
        try:
            shortcuts = self.query_one("#browse-shortcuts", Static)
        except Exception:
            return
        count = len(self.marked)
        narrow = self.size.width < 100
        current_key = self._song_key(self.results[self.selected_index]) if self.results else None
        toggle = "Unmark" if current_key is not None and current_key in self.marked else "Mark"
        if narrow:
            text = (
                f"Space {toggle.lower()} · a add selected · ? help"
                if count
                else "↑↓ move · Enter details · a add · ? help"
            )
        elif count:
            text = f"↑↓ Move · Enter Details · Space {toggle} · a Add selected · c Cover · ? Help"
        else:
            text = "↑↓ Move · Enter Details · Space Mark · a Add · c Cover · ? Help"
        shortcuts.update(Text(text, no_wrap=True, overflow="ellipsis"))

    @staticmethod
    def _loading_status(request: SearchRequest) -> str:
        if request.lyrics:
            return f'Searching lyrics for "{request.query}"…{_filter_text(request.category, request.era)}'
        if request.query:
            return f'Searching for "{request.query}"…{_filter_text(request.category, request.era)}'
        return f"Searching: {_filter_values(request.category, request.era)}…"

    def _result_status(self, request: SearchRequest, page: CataloguePage) -> str:
        filters = _filter_text(request.category, request.era)
        selected = min(len(page.results), self.selected_index + 1)
        marked = f" · {self._marked_label()}" if self.marked else ""
        return (
            f"Result {selected} of {len(page.results)} loaded{marked}."
            f"{filters}"
        )

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self._update_shortcuts()
        if self.results:
            self._render_results()
            self.call_after_refresh(self._scroll_selection_into_view)


def _session_text(media: SongSessionMedia | None, error: str | None) -> str:
    if error:
        return f"Session media\nUnable to check the site: {error}"
    if media is None:
        return ""
    if media.empty:
        return "Session media\nNo session edit or session files on the site."
    lines = ["Session media"]
    for asset in media.edits:
        lines.append(f"Edit   {asset.name} · {asset.size_label}")
    for asset in media.files:
        lines.append(f"Files  {asset.name} · {asset.size_label}")
    keys = []
    if media.edits:
        keys.append("Press s to add the session edit")
    if media.files:
        keys.append("Press S to add the session files")
    lines.append(" · ".join(keys) + ".")
    return "\n".join(lines)


def _alternate_lines(titles: tuple[str, ...]) -> tuple[str, ...]:
    if not titles:
        return ()
    return (f"Also known as  {', '.join(titles)}",)


def _lyric_match_lines(line: str | None) -> tuple[str, ...]:
    if not line:
        return ()
    return ("", f"Lyric match    “{line}”")


def _lyrics_label(value: LyricAvailability) -> str:
    return {
        LyricAvailability.SYNCED: "Synced",
        LyricAvailability.PLAIN: "Plain",
        LyricAvailability.NONE: "None",
    }[value]


def _filter_text(category: str | None, era: str | None) -> str:
    values = _filter_values(category, era)
    return f"  Filters: {values}." if values else "  Filters: All."


def _filter_values(category: str | None, era: str | None) -> str:
    values = []
    if category:
        values.append(f"category={category}")
    if era:
        values.append(f"era={era}")
    return ", ".join(values)


def _empty_result_status(request: SearchRequest) -> str:
    if request.lyrics:
        return f'No lyrics contain "{request.query}".{_filter_text(request.category, request.era)}'
    if request.query:
        return f'No results for "{request.query}".{_filter_text(request.category, request.era)}'
    return f"No results for filters: {_filter_values(request.category, request.era)}."


def _select_value(select: Select) -> str | None:
    value = select.value
    return value if isinstance(value, str) and value else None


def _lyric_preview(details: SongDetails) -> str:
    if details.lyrics is LyricAvailability.SYNCED:
        text = details.synced_lyrics or ""
    elif details.lyrics is LyricAvailability.PLAIN:
        text = details.plain_lyrics or ""
    else:
        return "No lyrics available."
    lines = text.splitlines()
    preview = lines[:_PREVIEW_LINES]
    if len(lines) > _PREVIEW_LINES:
        preview.append("…")
    return "\n".join(preview) if preview else "No lyrics available."
