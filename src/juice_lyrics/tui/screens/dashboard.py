from __future__ import annotations

from collections.abc import Mapping, Callable, Iterable
from typing import Any

from rich.text import Text
from textual import work
from textual.containers import Container, Grid, Horizontal, Vertical
from textual.events import Resize, ScreenResume
from textual.widget import Widget
from textual.widgets import Static
from textual.worker import Worker, WorkerState

from ..palette import DARK
from ...services import LibraryStatus, QueueSnapshot
from ...services.catalogue import CatalogueStats
from .base import HubScreen

CatalogueStatsProvider = Callable[..., CatalogueStats]

_LOGO = (
    "█▀▀█ █▀▀█ █▀▀█",
    "▀▀▀█ ▀▀▀█ ▀▀▀█",
    "▀▀▀▀ ▀▀▀▀ ▀▀▀▀",
)
_ACTIONS = (
    ("2", "Browse", "search titles, alternate titles or lyrics"),
    ("3", "Library", "your songs, lyrics and maintenance"),
    ("4", "Downloads", "queue and run acquisitions"),
)
_BAR_WIDTH = 12
_GROUP_ROWS = 6


def meter(part: int, whole: int, width: int = _BAR_WIDTH) -> str:
    """A small text bar such as ``███████░░░░░``."""

    if whole <= 0:
        return "░" * width
    filled = round(width * min(1.0, max(0.0, part / whole)))
    return "█" * filled + "░" * (width - filled)


def _percent(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole > 0 else "—"


class DashboardScreen(HubScreen):
    """Home page: library health, the download queue and catalogue counts."""

    def __init__(
        self,
        settings: Any,
        *,
        library_status_provider: Callable[[Any], LibraryStatus],
        queue_snapshot_provider: Callable[[], QueueSnapshot],
        catalogue_stats_provider: CatalogueStatsProvider | None = None,
    ) -> None:
        super().__init__("dashboard", "Dashboard")
        self.settings = settings
        self._library_status_provider = library_status_provider
        self._queue_snapshot_provider = queue_snapshot_provider
        self._catalogue_stats_provider = catalogue_stats_provider
        self._refresh_worker: Worker[tuple[LibraryStatus | None, str | None]] | None = None
        self._queue_worker: Worker[tuple[QueueSnapshot | None, str | None]] | None = None
        self._stats_worker: Worker[tuple[CatalogueStats | None, str | None]] | None = None
        self._invalidated = False

    def compose_content(self) -> Iterable[Widget]:
        with Horizontal(id="dashboard-hero"):
            yield Static(Text("\n".join(_LOGO), style=f"bold {self.app.theme_variables['tint']}"), id="dashboard-logo")
            with Vertical(id="dashboard-intro"):
                yield Static(Text("Juice WRLD Music Hub", style="bold"), id="dashboard-tagline")
                yield Static(self._actions_text(), id="dashboard-actions")
        with Grid(id="dashboard-panels"):
            with Container(classes="dashboard-panel", id="library-panel"):
                yield Static("Library", classes="panel-title")
                yield Static("Loading…", id="library-data", markup=False)
                yield Static("", id="library-error", classes="panel-error", markup=False)
            with Container(classes="dashboard-panel", id="downloads-panel"):
                yield Static("Downloads", classes="panel-title")
                yield Static("Loading…", id="queue-data", markup=False)
                yield Static("", id="queue-error", classes="panel-error", markup=False)
            with Container(classes="dashboard-panel", id="catalogue-panel"):
                yield Static("Catalogue", classes="panel-title")
                yield Static("Loading…", id="catalogue-data", markup=False)
                yield Static("", id="catalogue-error", classes="panel-error", markup=False)

    def _actions_text(self) -> Text:
        text = Text()
        for index, (key, name, description) in enumerate(_ACTIONS):
            if index:
                text.append("\n")
            text.append(f" {key} ", style=f"bold {self.app.theme_variables['tint']}")
            text.append(f" {name}", style="bold")
            text.append(f"  {description}", style=self.app.theme_variables["faint"])
        return text

    def on_mount(self) -> None:
        self.refresh_snapshot(refresh_catalogue=False)

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self.set_class(event.size.width >= 110, "-dashboard-wide")
        self.set_class(event.size.height < 34, "-dashboard-compact")

    def on_screen_resume(self, event: ScreenResume) -> None:
        if self._invalidated:
            self.refresh_snapshot(refresh_catalogue=False)
        elif self._queue_worker is not None and self._queue_worker.is_finished:
            # Songs may have been queued, removed or downloaded meanwhile.
            self._queue_worker = self._load_queue()

    def refresh_snapshot(self, *, refresh_catalogue: bool = True) -> None:
        self._invalidated = False
        self.query_one("#library-data", Static).update("Loading library status…")
        self.query_one("#queue-data", Static).update("Loading queue status…")
        self.query_one("#library-error", Static).update("")
        self.query_one("#queue-error", Static).update("")
        self._refresh_worker = self._load_library()
        self._queue_worker = self._load_queue()
        if self._stats_worker is None or refresh_catalogue:
            self._load_catalogue(refresh=refresh_catalogue)

    def invalidate_snapshot(self) -> None:
        self._invalidated = True

    def _load_catalogue(self, *, refresh: bool) -> None:
        if self._catalogue_stats_provider is None:
            self.query_one("#catalogue-data", Static).update("Catalogue counts are not available.")
            return
        self.query_one("#catalogue-data", Static).update("Loading catalogue counts…")
        self.query_one("#catalogue-error", Static).update("")
        self._stats_worker = self._load_stats(refresh)

    @work(
        thread=True,
        exclusive=True,
        group="dashboard-library",
        exit_on_error=False,
    )
    def _load_library(self) -> tuple[LibraryStatus | None, str | None]:
        try:
            return self._library_status_provider(self.settings), None
        except Exception as exc:
            return None, str(exc) or type(exc).__name__

    @work(thread=True, exclusive=True, group="dashboard-queue", exit_on_error=False)
    def _load_queue(self) -> tuple[QueueSnapshot | None, str | None]:
        try:
            return self._queue_snapshot_provider(), None
        except Exception as exc:
            return None, str(exc) or type(exc).__name__

    @work(thread=True, exclusive=True, group="dashboard-catalogue", exit_on_error=False)
    def _load_stats(self, refresh: bool) -> tuple[CatalogueStats | None, str | None]:
        provider = self._catalogue_stats_provider
        if provider is None:
            return None, "Catalogue counts are not available"
        try:
            return provider(self.settings, refresh=refresh), None
        except Exception as exc:
            return None, str(exc) or type(exc).__name__

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is self._refresh_worker:
            if event.state is WorkerState.SUCCESS:
                self._render_library(*event.worker.result)
            elif event.state is WorkerState.ERROR:
                message = str(event.worker.error) if event.worker.error else "Unable to load library data"
                self._render_library(None, message)
        elif event.worker is self._queue_worker:
            if event.state is WorkerState.SUCCESS:
                self._render_queue(*event.worker.result)
            elif event.state is WorkerState.ERROR:
                message = str(event.worker.error) if event.worker.error else "Unable to load queue data"
                self._render_queue(None, message)
        elif event.worker is self._stats_worker:
            if event.state is WorkerState.SUCCESS:
                self._render_catalogue(*event.worker.result)
            elif event.state is WorkerState.ERROR:
                self._render_catalogue(None, "Unable to load catalogue counts")

    def _render_library(self, status: LibraryStatus | None, failure: str | None) -> None:
        error = self.query_one("#library-error", Static)
        if status is None:
            self.query_one("#library-data", Static).update(
                "Library data unavailable\n\nPress 5 for Settings"
            )
            error.update(f"Warning: {failure or 'Unknown library status error'}")
            return

        with_lyrics = status.embedded_synced_count + status.embedded_plain_count
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append(f"Path                 {status.library_path}\n")
        text.append(f"Audio tracks         {status.track_count}\n")
        text.append("Lyrics coverage      ")
        style = self.app.theme_variables["tint"]
        text.append(meter(with_lyrics, status.track_count), style=style)
        text.append(f" {_percent(with_lyrics, status.track_count)}\n")
        text.append(f"Synced lyrics        {status.embedded_synced_count}\n")
        text.append(f"Plain lyrics         {status.embedded_plain_count}\n")
        text.append(
            f"Missing / invalid    {status.missing_or_invalid_count}\n",
            style=self.app.theme_variables["bad"] if status.missing_or_invalid_count else "",
        )
        text.append(f"New / changed        {status.new_or_changed_count}\n")
        text.append(f"Backups              {status.backup_count}\n")
        text.append(f"rmpc LRC files       {status.rmpc_lrc_count}")
        self.query_one("#library-data", Static).update(text)
        error.update("\n".join(status.warnings))

    def _render_queue(self, snapshot: QueueSnapshot | None, failure: str | None) -> None:
        error = self.query_one("#queue-error", Static)
        if snapshot is None:
            self.query_one("#queue-data", Static).update("Queue data unavailable")
            error.update(f"Warning: {failure or 'Unknown queue status error'}")
            return

        waiting = sum(job.pending_item_count for job in snapshot.jobs)
        active = sum(job.active_item_count for job in snapshot.jobs)
        failed = sum(job.failed_item_count for job in snapshot.jobs)
        if not snapshot.jobs:
            waiting = snapshot.pending_job_count
            active = snapshot.active_job_count
            failed = snapshot.failed_job_count
        if waiting:
            lines = (
                f"{waiting} song{'s' if waiting != 1 else ''} ready to download",
                "",
                "Press 4 to Downloads",
            )
        elif active:
            lines = ("Downloading now", "", "Press 4 to Downloads")
        elif failed:
            label = "1 song needs attention" if failed == 1 else f"{failed} songs need attention"
            lines = (label, "", "Press 4 to Downloads")
        else:
            lines = ("Search for songs in Browse", "", "Press 2 to Browse")
        self.query_one("#queue-data", Static).update("\n".join(lines))
        error.update("")

    def _render_catalogue(self, stats: CatalogueStats | None, failure: str | None) -> None:
        data = self.query_one("#catalogue-data", Static)
        error = self.query_one("#catalogue-error", Static)
        if stats is None:
            data.update("Catalogue counts unavailable\n\nBrowse still works when the API is reachable.")
            error.update(f"Warning: {failure or 'Unknown catalogue error'}")
            return
        error.update("")
        data.update(catalogue_text(stats, self.app.theme_variables))


def catalogue_text(stats: CatalogueStats, colors: Mapping[str, str] = DARK) -> Text:
    """Render catalogue counts as labelled rows with small proportional bars."""

    text = Text(no_wrap=True, overflow="ellipsis")
    rows = 0
    if stats.total_songs is not None:
        text.append("Songs ", style="bold")
        text.append(f"{stats.total_songs:,}\n")
        rows += 1
    for label, count in stats.figures[:4]:
        text.append(f"{label[:20]:20} {count:,}\n")
        rows += 1
    for group in stats.groups[:2]:
        if rows:
            text.append("\n")
        text.append(f"{group.label}\n", style="bold")
        largest = max(count for _, count in group.counts)
        whole = stats.total_songs if stats.total_songs else largest
        for name, count in group.counts[:_GROUP_ROWS]:
            text.append(f"{name[:18]:18} ")
            text.append(meter(count, whole, 10), style=colors["tint"])
            text.append(f" {count:,}\n")
        hidden = len(group.counts) - _GROUP_ROWS
        if hidden > 0:
            text.append(f"…and {hidden} more\n", style=colors["faint"])
        rows += 1
    if not rows:
        text.append("No catalogue counts were returned.")
    text.rstrip()
    return text
