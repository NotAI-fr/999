from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from rich.text import Text
from textual import work
from textual.containers import Container, Grid, VerticalScroll
from textual.events import Key, Resize, ScreenResume
from textual.geometry import Region
from textual.widget import Widget
from textual.widgets import Static
from textual.worker import Worker, WorkerState

from ...services.download_queue import (
    DownloadExecutionStatus,
    DownloadProgress,
    DownloadAllPlan,
    DownloadAllResult,
    plan_download_all,
    QueueMutationResult,
    QueueMutationStatus,
    remove_queue_item,
    clear_download_queue,
    clear_completed_history,
    DownloadQueueItem,
    DownloadQueueItemStatus,
    DownloadQueueSnapshot,
)
from ...services.download_runner import DownloadFinished, DownloadRunner
from ..dialogs import ConfirmDialog
from ..row_list import RowList
from .base import HubScreen

QueueProvider = Callable[[], DownloadQueueSnapshot]
MutationProvider = Callable[..., QueueMutationResult]
BatchPlanProvider = Callable[..., DownloadAllPlan | DownloadAllResult]


@dataclass(frozen=True, slots=True)
class QueueLoadOutcome:
    snapshot: DownloadQueueSnapshot | None = None
    error: str | None = None


class DownloadAllDialog(ConfirmDialog[DownloadAllPlan]):
    def __init__(self, plan: DownloadAllPlan) -> None:
        count = len(plan.eligible)
        body = f"Download {count} {'song' if count == 1 else 'songs'}?\n\nLyrics will be added automatically."
        skipped = plan.failed_count + plan.active_count + plan.skipped_count
        if skipped:
            body += f"\n\n{skipped} other {'song' if skipped == 1 else 'songs'} will be left alone."
        super().__init__("Download queue", body, confirm="Download", answer=plan)


class DownloadsScreen(HubScreen):
    """Track-oriented view over the durable acquisition queue."""

    def __init__(
        self,
        settings: object,
        *,
        queue_provider: QueueProvider,
        runner: DownloadRunner,
        remove_provider: MutationProvider = remove_queue_item,
        clear_provider: MutationProvider = clear_download_queue,
        history_provider: MutationProvider = clear_completed_history,
        batch_plan_provider: BatchPlanProvider = plan_download_all,
    ) -> None:
        super().__init__("downloads", "Downloads")
        self.settings = settings
        self._queue_provider = queue_provider
        self._runner = runner
        self._remove_provider = remove_provider
        self._clear_provider = clear_provider
        self._history_provider = history_provider
        self._batch_plan_provider = batch_plan_provider
        self.snapshot: DownloadQueueSnapshot | None = None
        self.items: tuple[DownloadQueueItem, ...] = ()
        self.selected_index = 0
        self._details_mode = False
        self._refresh_worker: Worker[QueueLoadOutcome] | None = None
        self._mutation_worker: Worker[QueueMutationResult] | None = None
        self._batch_plan_worker: Worker[DownloadAllPlan | DownloadAllResult] | None = None
        # The song whose progress the list last showed.
        self._shown_reference: str | None = None
        self._completion_message: tuple[str, bool] | None = None

    def compose_content(self) -> Iterable[Widget]:
        yield Static("Waiting 0 · Downloading 0 · Adding lyrics 0 · Failed 0 · Complete 0", id="downloads-summary", markup=False)
        yield Static("Loading download queue…", id="downloads-status", markup=False)
        with Grid(id="downloads-main"):
            with Container(classes="downloads-panel", id="download-queue-panel"):
                yield Static("Queue · loading", classes="panel-title", id="download-queue-title")
                with VerticalScroll(id="download-queue-scroll"):
                    yield RowList("Loading queue…", id="download-queue")
            with Container(classes="downloads-panel", id="download-details-panel"):
                yield Static("Track details", classes="panel-title")
                with VerticalScroll(id="download-details-scroll"):
                    yield Static("Select a queued song to inspect it.", id="download-details", markup=False)
        yield Static("↑↓ Move · Enter Details · A Download queue · ? Help", id="downloads-position", markup=False)

    def on_screen_resume(self, event: ScreenResume) -> None:
        if self.snapshot is None and self._refresh_worker is None:
            self.refresh_snapshot()

    def invalidate_snapshot(self) -> None:
        self.snapshot = None
        self._refresh_worker = None

    def refresh_snapshot(self) -> None:
        activity = self._runner.activity
        if activity.running and not activity.is_batch:
            self.notify("The selected download is still running.")
            return
        if self.snapshot is None:
            self.query_one("#download-queue", RowList).show_message("Loading queue…")
            self.query_one("#download-details", Static).update("Waiting for queue data…")
        status = self.query_one("#downloads-status", Static)
        status.update("Refreshing download queue…")
        status.remove_class("-error")
        self._refresh_worker = self._load_queue()

    @work(thread=True, exclusive=True, group="downloads-queue", exit_on_error=False)
    def _load_queue(self) -> QueueLoadOutcome:
        try:
            return QueueLoadOutcome(snapshot=self._queue_provider())
        except Exception as exc:
            return QueueLoadOutcome(error=str(exc) or type(exc).__name__)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is self._mutation_worker:
            if event.state not in {WorkerState.SUCCESS, WorkerState.ERROR}:
                return
            self._mutation_worker = None
            if event.state is WorkerState.SUCCESS: self._apply_mutation(event.worker.result)
            elif event.state is WorkerState.ERROR: self._apply_mutation(QueueMutationResult(QueueMutationStatus.STORE_FAILED, "Queue update failed safely."))
            return
        if event.worker is self._batch_plan_worker:
            if event.state not in {WorkerState.SUCCESS, WorkerState.ERROR}:
                return
            self._batch_plan_worker = None
            if event.state is WorkerState.SUCCESS: self._apply_batch_plan(event.worker.result)
            else:
                detail = str(event.worker.error) if event.worker.error else "Unknown planning error"
                self._set_status(f"Unable to prepare the download queue: {detail}", error=True)
            return
        if event.worker is not self._refresh_worker:
            return
        if self.app.screen is not self:
            # Textual unmounts the screen's widgets after section navigation.
            # Discard this now-stale read and load a fresh snapshot on resume.
            self._refresh_worker = None
            return
        if event.state is WorkerState.SUCCESS:
            self._apply_queue(event.worker.result)
        elif event.state is WorkerState.ERROR:
            message = str(event.worker.error) if event.worker.error else "Unable to load Downloads"
            self._apply_queue(QueueLoadOutcome(error=message))

    def _apply_queue(self, outcome: QueueLoadOutcome) -> None:
        status = self.query_one("#downloads-status", Static)
        if outcome.error or outcome.snapshot is None:
            status.update(f"Queue unavailable: {outcome.error or 'Unknown queue error'}")
            status.add_class("-error")
            if self.snapshot is None:
                self.items = ()
                self.query_one("#download-queue-title", Static).update("Queue · unavailable")
                self.query_one("#download-queue", RowList).show_message("Unable to load the download queue.")
                self.query_one("#download-details", Static).update("Queue details are unavailable.")
                self.query_one("#downloads-position", Static).update("? Help · r Refresh")
            return

        previous = self.selected_item.reference if self.selected_item is not None else None
        self.snapshot = outcome.snapshot
        self.items = outcome.snapshot.items
        self.selected_index = next((index for index, item in enumerate(self.items) if item.reference == previous), 0)
        if self.selected_item is None or self.selected_item.reference != previous:
            self._details_mode = False
            self.remove_class("-details-mode")
        self._render_summary()
        self._render_items()
        self._render_selected_details()
        if self.items:
            self._update_context_status()
            self._update_position()
            self.call_after_refresh(self._scroll_selected_into_view)
        else:
            status.update("Search for songs in Browse · Press 2")
            self.query_one("#downloads-position", Static).update("2 Browse songs · ? Help")
        if self._completion_message is not None:
            message, error = self._completion_message
            self._set_status(message, error=error)
            self._completion_message = None
        self._show_activity_status()

    @property
    def selected_item(self) -> DownloadQueueItem | None:
        return self.items[self.selected_index] if self.items else None

    def _render_summary(self) -> None:
        if self.snapshot is None:
            return
        snapshot = self.snapshot
        self.query_one("#downloads-summary", Static).update(
            f"Waiting {snapshot.queued_count} · Downloading {snapshot.downloading_count} · Adding lyrics {snapshot.processing_count} · Failed {snapshot.failed_count} · Complete {snapshot.completed_count}"
        )

    def _render_items(self) -> None:
        position = f" · {self.selected_index + 1}/{len(self.items)}" if self.items else ""
        self.query_one("#download-queue-title", Static).update(f"Downloads · {len(self.items)} active{position}")
        if not self.items:
            self.query_one("#download-queue", RowList).show_message("Nothing waiting to download.")
            return
        self.query_one("#download-queue", RowList).show(len(self.items), self._item_row)

    def _item_row(self, index: int) -> str:
        item = self.items[index]
        marker = ">" if index == self.selected_index else " "
        live = self._live_progress(item)
        status = _progress_status(live) if live else item.status
        error = " · error" if status in {DownloadQueueItemStatus.FAILED, DownloadQueueItemStatus.NEEDS_ATTENTION} else ""
        return f"{marker} {_status_label(status):<15} {item.title[:32]:32} {_progress_label(item, live)}{error}"

    def _live_progress(self, item: DownloadQueueItem) -> DownloadProgress | None:
        song = self._runner.activity.song
        return song if song is not None and song.reference == item.reference else None

    def _render_selected_details(self, *, keep_scroll: bool = False) -> None:
        item = self.selected_item
        details = self.query_one("#download-details", Static)
        if not keep_scroll:
            self.query_one("#download-details-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
        if item is None:
            details.update("No active queue item selected.")
            return
        live = self._live_progress(item)
        lines = [
            item.title, "",
            f"Artist         {item.artist or 'Unknown'}",
            f"Category       {item.category or 'Unknown'}",
            f"Era            {item.era or 'Unknown'}",
            f"Destination    {item.destination or 'Unavailable'}",
            f"Status         {_status_label(_progress_status(live) if live else item.status)}",
            f"Progress       {_progress_label(item, live)}",
            f"Added          {_timestamp(item.queued_at)}",
            f"Try again      {'Available' if item.retryable else 'Not available'}",
        ]
        if item.failure_stage:
            lines.append(f"Failure        {item.failure_stage}")
        if item.error:
            lines.append(f"Error          {_concise_error(item.error)}")
        if item.internal_reference:
            lines.extend(("", "Troubleshooting", f"Internal ref   {item.internal_reference}"))
        details.update(Text("\n".join(lines), overflow="ellipsis"))

    def _update_position(self) -> None:
        if self.items:
            item = self.selected_item
            if item and item.status is DownloadQueueItemStatus.FAILED:
                actions = "↑↓ Move · Enter Details · t Retry · A Download queue · ? Help"
            elif item and item.status is DownloadQueueItemStatus.QUEUED:
                actions = "↑↓ Move · Enter Details · d Download · A Queue · ? Help"
            elif item and item.status is DownloadQueueItemStatus.DOWNLOADING:
                actions = "Downloading · Enter Details · ? Help"
            elif item and item.status is DownloadQueueItemStatus.PROCESSING:
                actions = "Adding lyrics · Enter Details · ? Help"
            else:
                actions = "↑↓ Move · Enter Details · ? Help"
            self.query_one("#downloads-position", Static).update(actions)

    def _update_context_status(self) -> None:
        if self._runner.running or self._completion_message is not None:
            return
        item = self.selected_item
        if item is None:
            self._set_status("Search for songs in Browse · Press 2")
        elif item.status is DownloadQueueItemStatus.QUEUED:
            self._set_status("Ready to download · A Download queue")
        elif item.status is DownloadQueueItemStatus.FAILED:
            self._set_status("Download failed · t Try again", error=True)
        elif item.status is DownloadQueueItemStatus.DOWNLOADING:
            self._set_status("Downloading · queue management is temporarily limited")
        elif item.status is DownloadQueueItemStatus.PROCESSING:
            self._set_status("Adding lyrics and updating your library")

    def on_key(self, event: Key) -> None:
        if event.key == "escape" and self._details_mode:
            self._details_mode = False
            self.remove_class("-details-mode")
            self._update_position()
        elif event.key == "enter" and self.selected_item is not None:
            self._details_mode = True
            self.add_class("-details-mode")
            self.query_one("#download-details-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
            self._update_position()
        elif event.key == "d":
            self._download_selected()
        elif event.key == "t":
            self._retry_selected()
        elif event.key == "s":
            self._request_stop()
        elif event.key == "x":
            self._remove_selected()
        elif event.key == "c":
            self._confirm_clear_queue()
        elif event.key in {"H", "shift+h"}:
            self._confirm_clear_history()
        elif event.key in {"A", "shift+a"}:
            self._download_all()
        elif event.key in ("pagedown", "pageup") and self._details_mode:
            scroll = self.query_one("#download-details-scroll", VerticalScroll)
            (scroll.scroll_page_down if event.key == "pagedown" else scroll.scroll_page_up)(animate=False)
        elif event.key in ("down", "j"):
            self._select_item(self.selected_index + 1)
        elif event.key in ("up", "k"):
            self._select_item(self.selected_index - 1)
        elif event.key == "home":
            self._select_item(0)
        elif event.key == "end":
            self._select_item(len(self.items) - 1)
        elif event.key in ("pagedown", "pageup"):
            scroll = self.query_one("#download-queue-scroll", VerticalScroll)
            step = max(1, scroll.size.height - 1)
            self._select_item(self.selected_index + (step if event.key == "pagedown" else -step))
        else:
            return
        event.prevent_default()
        event.stop()

    def _request_stop(self) -> None:
        if not self._runner.activity.is_batch or not self._runner.stop_after_current():
            self._set_status("The queue is not being downloaded.")
            return
        self._set_status("Stopping after the current song…")

    def _busy(self) -> bool:
        if self._batch_plan_worker is None and not self._runner.running:
            return False
        self._set_status("Another download is already in progress.", error=True)
        return True

    def _retry_selected(self) -> None:
        if self._busy():
            return
        item = self.selected_item
        if item is None or item.status is not DownloadQueueItemStatus.FAILED:
            self._set_status("Select a failed song to retry.", error=True); return
        if self._runner.retry(item.reference, item.title):
            self._show_started(item)

    def _remove_selected(self) -> None:
        item = self.selected_item
        if item is None or item.status not in {DownloadQueueItemStatus.QUEUED, DownloadQueueItemStatus.FAILED}:
            self._set_status("Select a queued or failed song to remove.", error=True); return
        if self._mutation_worker is None:
            self._mutation_worker = self._mutate(self._remove_provider, item.reference)

    def _download_all(self) -> None:
        if self._busy():
            return
        self._set_status("Preparing the download queue…")
        self._batch_plan_worker = self._prepare_batch()

    @work(thread=True, exclusive=True, group="download-all-plan", exit_on_error=False)
    def _prepare_batch(self) -> DownloadAllPlan | DownloadAllResult:
        return self._batch_plan_provider(self.settings)

    def _apply_batch_plan(self, result: DownloadAllPlan | DownloadAllResult) -> None:
        if isinstance(result, DownloadAllResult): self._set_status(result.message, error=True); return
        if not result.eligible:
            self._set_status(f"No eligible songs. Failed: {result.failed_count} · Active: {result.active_count}"); return
        self.app.push_screen(DownloadAllDialog(result), self._batch_dialog_closed)

    def _batch_dialog_closed(self, plan: DownloadAllPlan | None) -> None:
        if plan is not None:
            self._runner.start_all(plan)

    def _confirm_clear_queue(self) -> None:
        if self.snapshot is None or not (self.snapshot.queued_count or self.snapshot.failed_count):
            self._set_status("The queue has no waiting or failed songs."); return
        active = self.snapshot.downloading_count + self.snapshot.processing_count
        removable = self.snapshot.queued_count + self.snapshot.failed_count
        body = f"Clear {removable} waiting or failed song{'s' if removable != 1 else ''}?"
        if active:
            body += f"\n\n{active} active song{'s' if active != 1 else ''} will remain."
        body += "\n\nDownloaded music and lyrics will not be deleted."
        self.app.push_screen(ConfirmDialog("Clear queue", body, confirm="Clear queue", answer=True), self._cleanup_closed)

    def _confirm_clear_history(self) -> None:
        if self.snapshot is None or self.snapshot.completed_count == 0:
            self._set_status("There is no completed history to clear."); return
        if self._mutation_worker is None:
            self._mutation_worker = self._mutate(self._history_provider)

    def _cleanup_closed(self, confirmed: bool | None) -> None:
        if confirmed and self._mutation_worker is None:
            self._mutation_worker = self._mutate(self._clear_provider)

    @work(thread=True, exclusive=True, group="queue-mutation", exit_on_error=False)
    def _mutate(self, provider: MutationProvider, *args: object) -> QueueMutationResult:
        return provider(*args)

    def _apply_mutation(self, result: QueueMutationResult) -> None:
        self._completion_message = (result.message, result.status is not QueueMutationStatus.COMPLETED)
        self.snapshot = None
        if self.app.screen is self: self.refresh_snapshot()

    def _download_selected(self) -> None:
        if self._busy():
            return
        item = self.selected_item
        if item is None:
            self._set_status("Select a queued song first.", error=True)
            return
        if item.status is DownloadQueueItemStatus.FAILED:
            self._set_status("This song failed. Press t to try again.", error=True)
            return
        if item.status in {DownloadQueueItemStatus.DOWNLOADING, DownloadQueueItemStatus.PROCESSING}:
            self._set_status("This song is already downloading or processing.", error=True)
            return
        if item.status is not DownloadQueueItemStatus.QUEUED:
            self._set_status("This song is not eligible for Download selected.", error=True)
            return
        if self._runner.start_one(item.reference, item.title):
            self._show_started(item)

    def _show_started(self, item: DownloadQueueItem) -> None:
        self._shown_reference = item.reference
        self._render_items()
        self._render_selected_details()
        self._set_status(f"Starting {item.title}…")

    def downloads_changed(self) -> None:
        """Show how far the running download is. Called by the app."""

        if self.app.screen is not self:
            return
        song = self._runner.activity.song
        if song is None:
            return
        if song.reference != self._shown_reference:
            # The queue moved on to the next song, so the one before it is done.
            self._shown_reference = song.reference
            if self._refresh_worker is None or self._refresh_worker.is_finished:
                self._refresh_worker = self._load_queue()
        rows = self.query_one("#download-queue", RowList)
        rows.redraw(*(index for index, item in enumerate(self.items) if item.reference == song.reference))
        if self.selected_item is not None and self.selected_item.reference == song.reference:
            self._render_selected_details(keep_scroll=True)
        self._show_activity_status()

    def _show_activity_status(self) -> None:
        activity = self._runner.activity
        song = activity.song
        if song is None:
            return
        if activity.is_batch:
            hint = "stopping after this song" if activity.stopping else "s Stop after this song"
            self._set_status(f"Downloading {activity.position} of {activity.total} · {activity.title} · {hint}")
        elif song.status is DownloadExecutionStatus.PROCESSING:
            self._set_status("Adding lyrics and updating your library…")
        else:
            self._set_status(song.message or f"Starting {activity.title}…")

    def download_finished(self, finished: DownloadFinished) -> None:
        """Show the result and read the queue again. Called by the app."""

        self._shown_reference = None
        self.snapshot = None
        self._completion_message = (finished.message, not finished.ok)
        if self.app.screen is self:
            self.refresh_snapshot()
        else:
            self._refresh_worker = None

    def _set_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#downloads-status", Static)
        status.update(message)
        status.set_class(error, "-error")

    def _select_item(self, index: int) -> None:
        if not self.items:
            return
        self.selected_index = max(0, min(len(self.items) - 1, index))
        self._render_items()
        self._render_selected_details()
        self._update_context_status()
        self._update_position()
        self.call_after_refresh(self._scroll_selected_into_view)

    def _scroll_selected_into_view(self) -> None:
        if self.items:
            scroll = self.query_one("#download-queue-scroll", VerticalScroll)
            scroll.scroll_to_region(Region(0, self.selected_index, max(1, scroll.virtual_size.width), 1), animate=False, immediate=True, x_axis=False)

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self.set_class(event.size.width < 90, "-downloads-narrow")
        if self.items:
            self.call_after_refresh(self._scroll_selected_into_view)


def _status_label(status: DownloadQueueItemStatus) -> str:
    return {
        DownloadQueueItemStatus.QUEUED: "Waiting",
        DownloadQueueItemStatus.DOWNLOADING: "Downloading",
        DownloadQueueItemStatus.PROCESSING: "Adding lyrics",
        DownloadQueueItemStatus.COMPLETED: "Complete",
        DownloadQueueItemStatus.FAILED: "Failed",
        DownloadQueueItemStatus.NEEDS_ATTENTION: "Needs attention",
    }[status]


def _progress_label(item: DownloadQueueItem, live: DownloadProgress | None = None) -> str:
    if live is not None:
        if live.percent is not None:
            return f"{live.percent}% ({live.bytes_written}/{live.total_bytes} bytes)"
        if live.bytes_written:
            return f"{live.bytes_written} bytes"
        return _execution_status_label(live.status)
    percent = item.progress_percent
    if percent is not None:
        return f"{percent}% ({item.bytes_written}/{item.expected_bytes} bytes)"
    return f"{item.bytes_written} bytes" if item.bytes_written else "Not started"


def _progress_status(progress: DownloadProgress) -> DownloadQueueItemStatus:
    if progress.status is DownloadExecutionStatus.PROCESSING:
        return DownloadQueueItemStatus.PROCESSING
    if progress.status is DownloadExecutionStatus.FAILED:
        return DownloadQueueItemStatus.FAILED
    if progress.status is DownloadExecutionStatus.COMPLETED:
        return DownloadQueueItemStatus.COMPLETED
    return DownloadQueueItemStatus.DOWNLOADING


def _execution_status_label(status: DownloadExecutionStatus) -> str:
    return {
        DownloadExecutionStatus.READY: "Ready",
        DownloadExecutionStatus.DOWNLOADING: "Downloading",
        DownloadExecutionStatus.PROCESSING: "Adding lyrics",
        DownloadExecutionStatus.COMPLETED: "Complete",
        DownloadExecutionStatus.FAILED: "Failed",
        DownloadExecutionStatus.NOT_FOUND: "Not found",
        DownloadExecutionStatus.NOT_ELIGIBLE: "Not eligible",
        DownloadExecutionStatus.ALREADY_RUNNING: "Already running",
        DownloadExecutionStatus.RETRY_REQUIRED: "Retry required",
        DownloadExecutionStatus.STORE_FAILED: "Queue unavailable",
    }[status]


def _concise_error(error: str, limit: int = 240) -> str:
    text = " ".join(error.splitlines()).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _timestamp(value: str | None) -> str:
    if not value:
        return "Unavailable"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    zone = f" {parsed.tzname()}" if parsed.tzinfo and parsed.tzname() else ""
    return parsed.strftime("%Y-%m-%d %H:%M:%S") + zone
