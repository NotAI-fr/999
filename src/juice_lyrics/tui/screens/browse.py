from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from rich.cells import cell_len
from rich.console import Group
from rich.text import Text
from textual import work
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.events import Click, Key, Resize, ScreenResume
from textual.geometry import Region
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Input, Select, Static
from textual.worker import Worker, WorkerState, get_current_worker

from ...services.catalogue import (
    CatalogueFilterMetadata,
    CataloguePage,
    CatalogueSearchResult,
    LyricAvailability,
    SongDetails,
    matched_alternate_title,
)
from ...services.download_queue import (
    DownloadQueueItemStatus,
    DownloadQueueSnapshot,
    QueueAddPlan,
    QueueAddResult,
    QueueAddStatus,
    QueueBatchAddPlan,
    QueueBatchAddResult,
    QueueBatchAddStatus,
)
from ...playback import PlayerUnavailable
from ...services.owned_songs import OwnedSongs
from ...services.preview import PreviewTrack, preview_track, session_edit_track
from ...services.queue_additions import plan_media_or_session_edit, was_added
from ...services.recording_sessions import RECORDING_SESSION, is_session, join_sessions
from ...services.session_media import SessionAssetKind, SongSessionMedia, format_size
from ..icons import icon_set
from ..dialogs import ConfirmDialog, LyricsDialog, MenuDialog, SongInfoDialog
from ..player_bar import fit
from ..row_list import RowList
from ..song_info import basic_fields, fields_table, long_fields, main_fields
from .base import HubScreen, Keys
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
OwnedProvider = Callable[[Any], OwnedSongs]
_UNFINISHED = {
    DownloadQueueItemStatus.QUEUED,
    DownloadQueueItemStatus.DOWNLOADING,
    DownloadQueueItemStatus.PROCESSING,
}
_PAGE_SIZE = 50
_SESSION_PAGE_SIZE = 100
_MOST_SESSION_PAGES = 20
# Load the next songs when fewer than this many are left below the screen.
_READ_AHEAD = 20
# Wait until the selection rests before asking the site for a song's lyrics.
_DETAILS_DELAY = 0.25
# The entry of a session repeats these about the leak, not the recording.
_NOT_FROM_SESSION = {"Surfaced", "Version", "Released", "Previewed", "File names", "Originals", "Tempo"}
_LINE_TIMING = re.compile(r"^(?:\[\d+:\d+(?:[.:]\d+)?\])+\s*")
_SEARCH_MODES = (("Titles", "title"), ("Lyrics", "lyrics"))
_QUERY_PLACEHOLDERS = {
    "title": "Search songs",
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
            sections = ("home", "browse", "library", "downloads", "settings")
            self.app.action_show_section(sections[int(event.key) - 1])
            event.prevent_default()
            event.stop()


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
class OwnedOutcome:
    songs: OwnedSongs | None
    files: dict[str, Path]
    waiting: frozenset[str] = frozenset()
    # Songs in Downloads that have not started, with their place in the queue.
    queued: dict[str, str] = field(default_factory=dict)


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


@dataclass(frozen=True, slots=True)
class SessionPreviewOutcome:
    results: tuple[CatalogueSearchResult, ...]
    index: int
    track: PreviewTrack | None = None
    error: str | None = None


class BrowseScreen(HubScreen):
    """Search the catalogue, listen, and download."""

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
        owned_provider: OwnedProvider = OwnedSongs,
        downloads_provider: Callable[[], DownloadQueueSnapshot] | None = None,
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
        self._owned_provider = owned_provider
        self._downloads_provider = downloads_provider
        self._icons = icon_set(settings.icons)
        # Every song loaded so far; current_page is the last page of them.
        self.results: tuple[CatalogueSearchResult, ...] = ()
        # The same as the site sent them, before sessions join their song.
        self._entries: tuple[CatalogueSearchResult, ...] = ()
        self._sessions: tuple[CatalogueSearchResult, ...] = ()
        self._sessions_worker: Worker | None = None
        self.current_page: CataloguePage | None = None
        self.selected_index = 0
        self.last_request: SearchRequest | None = None
        self.marked: dict[str, CatalogueSearchResult] = {}
        self._search_worker: Worker[SearchOutcome] | None = None
        self._more_worker: Worker[SearchOutcome] | None = None
        self._details_worker: Worker[DetailsOutcome] | None = None
        self._details_timer: Timer | None = None
        self._details_loading: CatalogueSearchResult | None = None
        self._lyrics_dialog: LyricsDialog | None = None
        self._lyrics_song: CatalogueSearchResult | None = None
        self._details: dict[str, DetailsOutcome] = {}
        self._owned_worker: Worker[OwnedOutcome] | None = None
        self._owned_songs: OwnedSongs | None = None
        self.owned: dict[str, Path] = {}
        # Songs in Downloads that are waiting or being downloaded.
        self.waiting: frozenset[str] = frozenset()
        self.queued: dict[str, str] = {}
        # The songs that are being added should wait in Downloads.
        self._for_later = False
        # A search that was typed on Home.
        self._asked_for = ""
        self._filters_worker: Worker[FiltersOutcome] | None = None
        self._queue_plan_worker: Worker[QueuePlanOutcome] | None = None
        self._queue_add_worker: Worker[QueuePlanResult] | None = None
        self._session_preview_worker: Worker[SessionPreviewOutcome] | None = None
        self._applying_filters = False
        self._pending_add_ids: tuple[str, ...] = ()
        self._playing_row: int | None = None

    def compose_content(self) -> Iterable[Widget]:
        with Horizontal(id="browse-controls"):
            yield BrowseInput(placeholder=_QUERY_PLACEHOLDERS["title"], id="browse-query")
            yield BrowseSelect(list(_SEARCH_MODES), allow_blank=False, value="title", id="browse-mode")
            yield BrowseSelect([("All categories", "")], allow_blank=False, id="browse-category", disabled=True)
            yield BrowseSelect([("All eras", "")], allow_blank=False, id="browse-era", disabled=True)
        with Horizontal(id="browse-main"):
            with Container(id="browse-list"):
                yield Static("Search for a song, or choose a category or era.", id="browse-status", markup=False)
                with VerticalScroll(id="browse-results-scroll", can_focus=False):
                    yield RowList(id="browse-results")
            with VerticalScroll(id="browse-details-scroll", can_focus=False):
                yield Static("", id="browse-details", markup=False)

    def on_mount(self) -> None:
        super().on_mount()
        scroll = self.query_one("#browse-results-scroll", VerticalScroll)
        self.watch(scroll, "scroll_y", self._load_more_if_needed, init=False)

    def keys(self) -> Keys:
        if not self.results:
            return (("/", "Search"), ("m", "More"))
        if self.marked:
            return (
                ("a", f"{self._add_label} {len(self.marked)}"), ("Space", "Tick"),
                ("Enter", "More for these songs"), ("/", "Search"), ("m", "More"),
            )
        return (
            ("l", "Listen"), ("a", self._add_label), ("y", "Lyrics"), ("Enter", "More for this song"),
            ("Space", "Tick"), ("/", "Search"), ("m", "More"),
        )

    @property
    def _add_label(self) -> str:
        return "Download" if self.settings.start_downloads else "Queue"

    def search_for(self, query: str) -> None:
        """Search all songs for ``query``, now or when this section is first shown."""

        self._asked_for = query
        if self.is_mounted and self.app.screen is self:
            self._answer_search()

    def _answer_search(self) -> None:
        query, self._asked_for = self._asked_for, ""
        if not query:
            return
        self.query_one("#browse-query", Input).value = query
        with self.prevent(Select.Changed):
            self.query_one("#browse-mode", Select).value = "title"
            for name in ("#browse-category", "#browse-era"):
                if not self.query_one(name, Select).disabled:
                    self.query_one(name, Select).value = ""
        self.query_one("#browse-query", Input).placeholder = _QUERY_PLACEHOLDERS["title"]
        self.submit_search(refresh=False)

    def action_focus_search(self) -> None:
        # At once, so the first letters typed after / are not lost.
        self.set_focus(self.query_one("#browse-query", Input))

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
        self._find_owned()
        self.show_keys()
        self._answer_search()

    def submit_search(self, *, refresh: bool) -> None:
        query = self.query_one("#browse-query", Input).value.strip()
        category = _select_value(self.query_one("#browse-category", Select))
        era = _select_value(self.query_one("#browse-era", Select))
        lyrics = self._search_mode() == "lyrics"
        if lyrics and not query:
            self._set_status("Type a lyric line to search lyrics.", error=True)
            return
        if not query and not category and not era:
            self._set_status("Search for a song, or choose a category or era.", error=True)
            return

        request = SearchRequest(query, category, era, 1, refresh, lyrics)
        self._start_search(request)

    def _start_search(self, request: SearchRequest) -> None:
        if self.last_request is not None and self._logical_search(self.last_request) != self._logical_search(request):
            self.marked.clear()
        if request.refresh:
            self._details.clear()
            self._owned_songs = None
        self.last_request = request
        self._more_worker = None
        self.set_focus(None)
        self.results = self._entries = self._sessions = ()
        self._sessions_worker = None
        self.current_page = None
        self.selected_index = 0
        self.query_one("#browse-results", RowList).show_message("")
        self.query_one("#browse-details", Static).update("")
        self.query_one("#browse-results-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
        self._set_status("Searching…")
        self.show_keys()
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
        return self._search(request)

    @work(thread=True, exclusive=True, group="catalogue-more", exit_on_error=False)
    def _run_more(self, request: SearchRequest) -> SearchOutcome:
        return self._search(request)

    def _search(self, request: SearchRequest, page_size: int = _PAGE_SIZE) -> SearchOutcome:
        options: dict[str, Any] = {
            "category": request.category,
            "era": request.era,
            "page": request.page,
            "page_size": page_size,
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
                result = plan_media_or_session_edit(
                    self.settings,
                    selections,
                    media_planner=self._queue_plan_provider,
                    session_planner=self._session_plan_provider,
                )
            return QueuePlanOutcome(selections, result, marked, session_kind=session_kind)
        except Exception as exc:
            return QueuePlanOutcome(selections, marked=marked, error=str(exc) or type(exc).__name__, session_kind=session_kind)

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
        elif event.worker is self._more_worker:
            if event.state is WorkerState.SUCCESS:
                self._more_worker = None
                self._apply_more(event.worker.result)
        elif event.worker is self._sessions_worker:
            if event.state is WorkerState.SUCCESS and event.worker.result:
                self._apply_sessions(event.worker.result)
        elif event.worker is self._owned_worker:
            if event.state is WorkerState.SUCCESS:
                found = event.worker.result
                self._owned_songs, self.owned = found.songs, found.files
                self.waiting, self.queued = found.waiting, found.queued
                self._render_results()
                self._render_details()
        elif event.worker is self._details_worker:
            if event.state is WorkerState.SUCCESS:
                self._apply_details(event.worker.result)
        elif event.worker is self._session_preview_worker:
            if event.state is WorkerState.SUCCESS:
                self._session_preview_worker = None
                self._apply_session_preview(event.worker.result)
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
        size = _planned_size(outcome.result.plan)
        limit = self.settings.ask_above_mb * 1000**2
        if limit and size > limit and not self._for_later:
            self.app.push_screen(
                ConfirmDialog(
                    "Large download", f"This is {format_size(size)}. Download it?",
                    confirm="Download", answer=outcome.result.plan,
                ),
                self._large_download_answered,
            )
            return
        self._queue_add_worker = self._create_queue_item(outcome.result.plan)

    def _large_download_answered(self, plan: QueuePlan | None) -> None:
        if plan is None:
            self._show_count()
        elif self._queue_add_worker is None:
            self._queue_add_worker = self._create_queue_item(plan)

    @work(thread=True, exclusive=True, group="queue-add", exit_on_error=False)
    def _create_queue_item(self, plan: QueuePlan) -> QueuePlanResult:
        return self._queue_add_provider(plan)

    def _queue_add_completed(self, result: QueuePlanResult) -> None:
        if was_added(result):
            for song_id in self._pending_add_ids:
                self.marked.pop(song_id, None)
            if self._for_later:
                self._set_status(f"{result.message}, waiting in Downloads")
                self.app.queue_changed()
            else:
                self._set_status(result.message)
                self.app.start_downloads(result)
            self._render_results()
            self._find_owned()
            self.show_keys()
        else:
            self._set_status(result.message, error=True)
        self._pending_add_ids = ()

    def _apply_search(self, outcome: SearchOutcome) -> None:
        if outcome.error:
            self._set_status(f"Search failed: {outcome.error}", error=True)
            return
        page = outcome.page or CataloguePage((), 1, _PAGE_SIZE, 0, None, None)
        self.current_page = page
        self._entries = page.results
        self._join_sessions()
        for result in self.results:
            if (key := self._song_key(result)) in self.marked:
                self.marked[key] = result
        self._show_count()
        self.show_keys()
        if not self.results:
            return
        self._render_results()
        self._render_details()
        self._load_details_soon()
        self._find_owned()
        if outcome.request.category not in (None, "", RECORDING_SESSION):
            # The filter hides the sessions, so ask for them separately.
            self._sessions_worker = self._run_sessions(outcome.request)
        self.call_after_refresh(self._load_more_if_needed)

    @work(thread=True, exclusive=True, group="catalogue-sessions", exit_on_error=False)
    def _run_sessions(self, request: SearchRequest) -> tuple[CatalogueSearchResult, ...]:
        found: list[CatalogueSearchResult] = []
        for number in range(1, _MOST_SESSION_PAGES + 1):
            asked = replace(request, category=RECORDING_SESSION, page=number)
            page = self._search(asked, _SESSION_PAGE_SIZE).page
            if page is None or get_current_worker().is_cancelled:
                break
            found += filter(is_session, page.results)
            if page.next_page is None:
                break
        return tuple(found)

    def _join_sessions(self) -> bool:
        """Show a song and its recording session as one row.

        Returns whether the details of the selected row changed.
        """

        page, request = self.current_page, self.last_request
        selected = self.selected
        complete = page is not None and page.next_page is None and request is not None
        self.results = join_sessions(
            self._entries,
            others=self._sessions,
            complete=complete and not request.category and not request.era,
        )
        if selected is not None and self.results:
            # Rows above can be gone, or the selected one joined its song.
            self.selected_index = next(
                (index for index, song in enumerate(self.results) if selected in (song, song.recording)),
                min(self.selected_index, len(self.results) - 1),
            )
        now = self.selected
        return now is None or selected is None or now != selected or now.recording != selected.recording

    def _apply_sessions(self, sessions: tuple[CatalogueSearchResult, ...]) -> None:
        self._sessions = sessions
        changed = self._join_sessions()
        self._render_results()
        if changed:
            self._render_details()

    def _load_more_if_needed(self) -> None:
        """Fetch the next songs before the user gets to the end of the list."""

        page, request = self.current_page, self.last_request
        if page is None or request is None or page.next_page is None or self._more_worker is not None:
            return
        scroll = self.query_one("#browse-results-scroll", VerticalScroll)
        reached = max(self.selected_index, int(scroll.scroll_y) + scroll.size.height)
        if reached >= len(self.results) - _READ_AHEAD:
            self._more_worker = self._run_more(replace(request, page=page.next_page, refresh=False))

    def _apply_more(self, outcome: SearchOutcome) -> None:
        if outcome.error or outcome.page is None:
            self._set_status(f"More songs could not be loaded: {outcome.error}", error=True)
            return
        self.current_page = outcome.page
        self._entries = (*self._entries, *outcome.page.results)
        changed = self._join_sessions()
        self._render_results()
        if changed:
            self._render_details()
        self._show_count()
        self._find_owned()
        self.call_after_refresh(self._load_more_if_needed)

    def _apply_filters(self, outcome: FiltersOutcome) -> None:
        category = self.query_one("#browse-category", Select)
        era = self.query_one("#browse-era", Select)
        if outcome.error or outcome.metadata is None:
            category.set_options([("No categories", "")])
            era.set_options([("No eras", "")])
            category.disabled = era.disabled = True
            self._set_status(f"Categories and eras could not be loaded: {outcome.error or 'Unknown error'}", error=True)
            return
        self._applying_filters = True
        category.set_options([("All categories", ""), *((item.label, item.value) for item in outcome.metadata.categories)])
        era.set_options([("All eras", ""), *((item.label, item.value) for item in outcome.metadata.eras)])
        category.value = era.value = ""
        self._applying_filters = False
        category.disabled = era.disabled = False

    def _load_details_soon(self) -> None:
        if self._details_timer is not None:
            self._details_timer.stop()
        self._details_timer = self.set_timer(_DETAILS_DELAY, self._load_details)

    def _load_details(self) -> None:
        if self._details_timer is not None:
            self._details_timer.stop()
        selected = self.selected
        if selected is not None and self._song_key(selected) not in self._details and selected != self._details_loading:
            self._details_loading = selected
            self._details_worker = self._run_details(selected)

    def _apply_details(self, outcome: DetailsOutcome) -> None:
        if self._details_loading == outcome.result:
            self._details_loading = None
        key = self._song_key(outcome.result)
        if key is not None:
            self._details[key] = outcome
        if self.selected == outcome.result:
            self._render_details()
        if self._lyrics_dialog is not None and self._lyrics_song == outcome.result:
            self._lyrics_dialog.show(_lyrics_or_error(outcome))

    def _find_owned(self) -> None:
        if self.results:
            self._owned_worker = self._run_owned(self.results, self._owned_songs)

    @work(thread=True, exclusive=True, group="owned-songs", exit_on_error=False)
    def _run_owned(self, results: tuple[CatalogueSearchResult, ...], songs: OwnedSongs | None) -> OwnedOutcome:
        songs = songs or self._owned_provider(self.settings)
        waiting: frozenset[str] = frozenset()
        queued: dict[str, str] = {}
        if self._downloads_provider is not None:
            items = [item for item in self._downloads_provider().items if item.song_id]
            waiting = frozenset(item.song_id for item in items if item.status in _UNFINISHED)
            queued = {item.song_id: item.reference for item in items if item.status is DownloadQueueItemStatus.QUEUED}
        return OwnedOutcome(songs, songs.find(results), waiting, queued)

    def invalidate_owned(self) -> None:
        """The music folder changed, so look again."""

        self._owned_songs = None
        if self.app.screen is self:
            self._find_owned()

    @property
    def selected(self) -> CatalogueSearchResult | None:
        return self.results[self.selected_index] if self.results else None

    def on_key(self, event: Key) -> None:
        if any(select.expanded for select in self.query(Select)):
            return
        if isinstance(self.app.focused, (Input, Select)):
            return
        if event.key in ("down", "j"):
            self._select_index(self.selected_index + 1)
        elif event.key in ("up", "k"):
            self._select_index(self.selected_index - 1)
        elif event.key == "enter":
            self._open_song_menu()
        elif event.key == "a":
            self._add_selected_to_queue()
        elif event.key == "l":
            self._listen()
        elif event.key == "y":
            self._show_lyrics()
        elif event.key == "space":
            self._toggle_mark()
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

    def _open_song_menu(self) -> None:
        song = self.selected
        if song is None:
            return
        many = bool(self.marked)
        options = [("a", self._add_label)]
        if self.settings.start_downloads:
            options.append(("w", "Queue for later"))
        if not many:
            options = [("l", "Listen"), *options]
            if song.lyrics is not LyricAvailability.NONE:
                options.append(("y", "Lyrics"))
            options.append(("i", "Song info"))
        if self._session_plan_provider is not None:
            options += [("s", "Download the session edit"), ("f", "Download the session files")]
        if not many and song.media_path and self._cover_art_provider is not None:
            options.append(("c", "Cover art"))
        if many:
            options.append(("u", "Untick all"))
        options.append(("t", "Tick all in the list"))
        title = _songs(len(self.marked)) + " ticked" if many else song.title or "Unknown title"
        self.app.push_screen(MenuDialog(title, options), self._song_menu_chosen)

    def _song_menu_chosen(self, key: str | None) -> None:
        actions: dict[str, Callable[[], None]] = {
            "a": self._add_selected_to_queue,
            "l": self._listen,
            "y": self._show_lyrics,
            "i": self._show_info,
            "w": lambda: self._add_selected_to_queue(later=True),
            "s": lambda: self._add_selected_to_queue(SessionAssetKind.EDIT),
            "f": lambda: self._add_selected_to_queue(SessionAssetKind.FILES),
            "c": self._show_cover_art,
            "u": self._clear_marks,
            "t": self._mark_all,
        }
        if key is not None:
            actions[key]()

    def _show_info(self) -> None:
        song = self.selected
        if song is None:
            return
        key = self._song_key(song)
        owned = self.owned.get(key) if key is not None else None
        self.app.push_screen(SongInfoDialog(
            song.title or "Unknown title",
            (
                *basic_fields(song),
                *self._song_data(song),
                *long_fields(song),
                ("Recording", "\n".join(f"{label}: {value}" for label, value in _recording_facts(song))),
                ("Your file", str(owned) if owned is not None else "Not in your library"),
                ("On the site", song.media_path or "No main audio"),
                ("Site ID", key),
            ),
        ))

    def _song_data(self, song: CatalogueSearchResult) -> list[tuple[str, str | None]]:
        """What the panel and Song info both show, in the same order."""

        outcome = self._details.get(self._song_key(song) or "")
        session = outcome.session if outcome is not None else None
        failed = outcome is not None and (outcome.error or outcome.session_error)
        return [
            *main_fields(song),
            # These come last, because they arrive a moment later.
            ("Session edit", _assets(session.edits) if session is not None else None),
            ("Session files", _assets(session.files) if session is not None
             else "Could not be checked" if failed else None),
        ]

    def _show_lyrics(self) -> None:
        song = self.selected
        if song is None:
            return
        if song.lyrics is LyricAvailability.NONE:
            self._set_status("The site has no lyrics for this song.")
            return
        key = self._song_key(song)
        outcome = self._details.get(key or "")
        if outcome is not None and outcome.error and key is not None:
            # Opening the window again is the way to try again.
            del self._details[key]
            outcome = None
        self._lyrics_dialog = LyricsDialog(
            song.title or "Unknown title",
            "Loading…" if outcome is None else _lyrics_or_error(outcome),
        )
        self._lyrics_song = song
        self.app.push_screen(self._lyrics_dialog, self._lyrics_closed)
        if outcome is None:
            self._load_details()

    def _lyrics_closed(self, _result: None) -> None:
        self._lyrics_dialog = None

    def _add_selected_to_queue(self, session_kind: SessionAssetKind | None = None, *, later: bool = False) -> None:
        later = later or not self.settings.start_downloads
        if (self._queue_plan_worker is not None and not self._queue_plan_worker.is_finished) or self._queue_add_worker is not None:
            self._set_status("One moment, the last songs are still being added.")
            return
        if self.marked:
            selections = tuple(self.marked.values())
            marked = True
        elif self.results:
            selections = (self.results[self.selected_index],)
            marked = False
        else:
            self._set_status("Search for a song first.", error=True)
            return
        if session_kind is None and not later:
            selections = self._start_queued(selections)
            if not selections:
                return
        self._for_later = later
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
                self._set_status("This song has no audio to download.", error=True)
                return
            self._set_status("No main audio for this song; looking up its session edit on the site…")
            self._queue_plan_worker = self._plan_queue_add(selections, marked)
            return
        self._set_status("Adding to Downloads…")
        self._queue_plan_worker = self._plan_queue_add(selections, marked)

    def _start_queued(self, selections: tuple[CatalogueSearchResult, ...]) -> tuple[CatalogueSearchResult, ...]:
        """Start the songs that were queued for later. Returns the other ones."""

        keys = [key for song in selections if (key := self._song_key(song)) in self.queued]
        if not keys:
            return selections
        started = self.app.start_waiting([(self.queued[key], key) for key in keys])
        self._set_status(f"Started {_songs(len(keys))}" if started else "Already in line in Downloads.")
        for key in keys:
            self.marked.pop(key, None)
        self._render_results()
        self.show_keys()
        return tuple(song for song in selections if self._song_key(song) not in keys)

    def _listen(self) -> None:
        """Preview the selected song, or pause it when it is already playing."""

        if not self.results:
            self._set_status("Select a song first to listen to it.", error=True)
            return
        # A session edit that is still being looked up must not start later.
        self.workers.cancel_group(self, "session-preview")
        self._session_preview_worker = None
        results, index = self.results, self.selected_index
        result, preview = results[index], self.app.preview
        playing = preview.snapshot.track
        if playing is not None and playing.is_for(result):
            preview.toggle()
            return
        track = preview_track(self.settings, result)
        if track is not None:
            self._play(results, index, track)
        elif self._session_media_provider is None:
            self._set_status("This song has no audio to listen to.", error=True)
        else:
            self._set_status("No main audio for this song; looking up its session edit on the site…")
            self._session_preview_worker = self._find_session_edit(results, index)

    def _play(self, results: tuple[CatalogueSearchResult, ...], index: int, track: PreviewTrack) -> None:
        try:
            self.app.preview.play_from(self.settings, results, index, track)
        except (PlayerUnavailable, ValueError) as exc:
            self._set_status(str(exc), error=True)

    @work(thread=True, exclusive=True, group="session-preview", exit_on_error=False)
    def _find_session_edit(self, results: tuple[CatalogueSearchResult, ...], index: int) -> SessionPreviewOutcome:
        try:
            track = session_edit_track(self.settings, results[index], media_lookup=self._session_media_provider)
            return SessionPreviewOutcome(results, index, track)
        except Exception as exc:
            return SessionPreviewOutcome(results, index, error=str(exc) or type(exc).__name__)

    def _apply_session_preview(self, outcome: SessionPreviewOutcome) -> None:
        if outcome.error:
            self._set_status(f"Unable to look up the session edit: {outcome.error}", error=True)
        elif outcome.track is None:
            self._set_status("This song has no audio to listen to.", error=True)
        else:
            self._set_status(f"Playing the session edit of {outcome.results[outcome.index].title}.")
            self._play(outcome.results, outcome.index, outcome.track)

    def playing_changed(self) -> None:
        """Move the sign that marks the playing song."""

        track = self.app.preview.snapshot.track
        previous = self._playing_row
        self._playing_row = None if track is None else next(
            (index for index, result in enumerate(self.results) if track.is_for(result)), None
        )
        rows = [row for row in (previous, self._playing_row) if row is not None]
        self.query_one("#browse-results", RowList).redraw(*rows)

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
        if key is None:
            self._set_status("This song cannot be ticked, because the site gives it no ID.", error=True)
            return
        if key in self.marked:
            self.marked.pop(key)
        else:
            self.marked[key] = result
        self._marks_changed()
        self._select_index(self.selected_index + 1)

    def _mark_all(self) -> None:
        self.marked.update(
            (key, result)
            for result in self.results
            if result.downloadable and (key := self._song_key(result)) is not None
        )
        self._marks_changed()

    def _clear_marks(self) -> None:
        self.marked.clear()
        self._marks_changed()

    def _marks_changed(self) -> None:
        self._render_results()
        self._show_count()
        self.show_keys()

    def _move_viewport(self, direction: int) -> None:
        height = self.query_one("#browse-results-scroll", VerticalScroll).size.height
        self._select_index(self.selected_index + direction * max(1, height - 1))

    def _select_index(self, index: int) -> None:
        if not self.results:
            return
        previous = self.selected_index
        self.selected_index = max(0, min(len(self.results) - 1, index))
        if self.selected_index == previous:
            return
        self.query_one("#browse-results", RowList).selected = self.selected_index
        self._scroll_selection_into_view()
        self._render_details()
        self._load_details_soon()
        self._show_count()
        self._load_more_if_needed()

    def _scroll_selection_into_view(self) -> None:
        scroll = self.query_one("#browse-results-scroll", VerticalScroll)
        scroll.scroll_to_region(
            Region(0, self.selected_index, max(1, scroll.virtual_size.width), 1),
            animate=False,
            immediate=True,
            x_axis=False,
        )

    def on_click(self, event: Click) -> None:
        rows = self.query_one("#browse-results", RowList)
        if event.widget is rows and self.results:
            again = event.y == self.selected_index
            self._select_index(event.y)
            if again:
                self._open_song_menu()

    def _render_results(self) -> None:
        if not self.results:
            return
        rows = self.query_one("#browse-results", RowList)
        rows.show(len(self.results), self._result_row)
        rows.selected = self.selected_index

    def _result_row(self, index: int) -> Text:
        result = self.results[index]
        width = self.query_one("#browse-results", RowList).size.width
        colors = self.app.theme_variables
        faint = colors["ink"] if index == self.selected_index else colors["faint"]
        key = self._song_key(result)
        era_width = 8 if width >= 42 else 0
        title_width = max(8, width - era_width - 6 - (3 if self.marked else 0))
        title, sign = self._display_title(result), ""
        playing = self.app.preview.snapshot.track
        if playing is not None and playing.is_for(result):
            sign = " ▶"
        icon = "  ".join(icon for icon, _ in self._signs(result))
        icon = f" {icon}" if icon else ""
        # One free cell more after the icon: some fonts draw icons wider.
        shown = fit(title, min(cell_len(title), title_width - 2 - len(sign) - len(icon)))
        text = Text(no_wrap=True)
        if self.marked:
            ticked = key in self.marked
            text.append(
                f"{self._icons.ticked if ticked else self._icons.unticked}  ", colors["tint"] if ticked else faint
            )
        text.append(shown).append(sign, colors["tint"]).append(icon, faint)
        text.append(" " * (title_width - cell_len(shown) - len(sign) - len(icon)))
        if era_width:
            text.append(fit(result.era or "", era_width - 1) + " ", faint)
        return text.append(f"{result.length or '':6}", faint)

    def _signs(self, song: CatalogueSearchResult) -> list[tuple[str, str]]:
        """The small icons beside a title, with what they mean."""

        key = self._song_key(song)
        signs = []
        if key in self.owned:
            signs.append((self._icons.have, "In your library"))
        elif key in self.waiting:
            signs.append((self._icons.waiting, "In Downloads"))
        elif not song.downloadable and not is_session(song):
            signs.append((self._icons.no_audio, "No audio on the site"))
        if song.recording is not None:
            signs.append((self._icons.session, "Has a recording session"))
        elif is_session(song):
            signs.append((self._icons.session, "Recording session" + ("" if song.downloadable else ", no audio on the site")))
        return signs

    def _display_title(self, result: CatalogueSearchResult) -> str:
        title = result.title or "Unknown title"
        request = self.last_request
        if request is None or request.lyrics:
            return title
        alternate = matched_alternate_title(result, request.query)
        return f"{title} (aka {alternate})" if alternate else title

    def _render_details(self) -> None:
        song = self.selected
        if song is None:
            return
        colors = self.app.theme_variables
        faint = colors["faint"]
        head = Text().append(song.title or "Unknown title", "bold")
        head.append("\n" + " · ".join(filter(None, (song.era, song.category, song.length))), faint)
        if song.alternate_titles:
            head.append("\nAlso called " + ", ".join(song.alternate_titles), faint)
        for icon, meaning in self._signs(song):
            head.append(f"\n{icon}  {meaning}", faint)
        if song.lyric_match:
            head.append(f"\n\n“{song.lyric_match}”", colors["tint"])
        head.append("\n")
        parts = [head, fields_table(self._song_data(song), faint)]
        if recording := _recording_facts(song):
            parts += [Text("\nRecording session", "bold"), fields_table(recording, faint)]
        self.query_one("#browse-details", Static).update(Group(*parts))
        self.query_one("#browse-details-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)

    def _set_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#browse-status", Static)
        status.update(message)
        status.set_class(error, "-error")

    def _show_count(self) -> None:
        """Say how many songs there are; replaces an older message."""

        page = self.current_page
        if page is None:
            return
        if not page.total_count and not self.results:
            self._set_status("No songs found. Try another title or filter.")
            return
        joined = len(self._entries) - len(self.results)
        message = _songs(max(page.total_count - joined, len(self.results)))
        if self.marked:
            message += f" · {len(self.marked)} ticked"
        self._set_status(message)

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self.set_class(event.size.width < 90, "-browse-narrow")
        if self.results:
            self.call_after_refresh(self._scroll_selection_into_view)


def _recording_facts(song: CatalogueSearchResult) -> list[tuple[str, str]]:
    """What the recording session's own entry adds to the song's."""

    if song.recording is None:
        return []
    return [fact for fact in song.recording.facts if fact not in song.facts and fact[0] not in _NOT_FROM_SESSION]


def _songs(count: int) -> str:
    return f"{count:,} song{'s' if count != 1 else ''}"


def _planned_size(plan: QueuePlan) -> int:
    songs = plan.eligible if isinstance(plan, QueueBatchAddPlan) else plan.items
    return sum(song.item.expected_size or 0 for song in songs)


def _assets(assets: Sequence[Any]) -> str:
    return "\n".join(f"{asset.name} · {asset.size_label}" for asset in assets)


def _lyrics_or_error(outcome: DetailsOutcome) -> str:
    if outcome.error or outcome.details is None:
        return f"The lyrics could not be loaded: {outcome.error or 'the site did not answer'}"
    return _lyrics_text(outcome.details) or "The site has no lyrics for this song."


def _lyrics_text(details: SongDetails) -> str:
    """The lyrics as people read them, without the timing."""

    if details.lyrics is LyricAvailability.SYNCED:
        lines = (details.synced_lyrics or "").splitlines()
        return "\n".join(_LINE_TIMING.sub("", line) for line in lines).strip()
    if details.lyrics is LyricAvailability.PLAIN:
        return (details.plain_lyrics or "").strip()
    return ""


def _select_value(select: Select) -> str | None:
    value = select.value
    return value if isinstance(value, str) and value else None
