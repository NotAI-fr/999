from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual import work
from textual.containers import VerticalScroll
from textual.events import Click, Key, Resize, ScreenResume
from textual.geometry import Region
from textual.widget import Widget
from textual.widgets import Static
from textual.worker import Worker, WorkerState

from ...services.catalogue import SongDetails
from ...services.download_queue import (
    DownloadAllPlan,
    DownloadAllResult,
    DownloadBatchStatus,
    DownloadExecutionStatus,
    DownloadProgress,
    DownloadQueueItem,
    DownloadQueueItemStatus,
    DownloadQueueSnapshot,
    QueueMutationResult,
    QueueMutationStatus,
    clear_completed_history,
    clear_download_queue,
    plan_download_all,
    remove_queue_item,
)
from ...services.download_runner import DownloadFinished, DownloadRunner
from ...services.session_media import format_size
from ..dialogs import ConfirmDialog, MenuDialog, SongInfoDialog
from ..player_bar import fit
from ..row_list import RowList
from ..song_info import basic_fields, long_fields, main_fields
from .base import HubScreen, Keys

QueueProvider = Callable[[], DownloadQueueSnapshot]
MutationProvider = Callable[..., QueueMutationResult]
BatchPlanProvider = Callable[..., DownloadAllPlan | DownloadAllResult]
DetailsProvider = Callable[..., SongDetails | None]
_ACTIVE = {DownloadQueueItemStatus.DOWNLOADING, DownloadQueueItemStatus.PROCESSING}
_FAILED = {DownloadQueueItemStatus.FAILED, DownloadQueueItemStatus.NEEDS_ATTENTION}
# Finished songs are in Library too, so the list only needs the latest.
_MOST_DONE = 50


@dataclass(frozen=True, slots=True)
class QueueLoadOutcome:
    snapshot: DownloadQueueSnapshot | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class DetailsOutcome:
    item: DownloadQueueItem
    details: SongDetails | None = None


class DownloadsScreen(HubScreen):
    """What is downloading, what comes next, what went wrong and what is done."""

    def __init__(
        self,
        settings: Any,
        *,
        queue_provider: QueueProvider,
        runner: DownloadRunner,
        details_provider: DetailsProvider,
        remove_provider: MutationProvider = remove_queue_item,
        clear_provider: MutationProvider = clear_download_queue,
        history_provider: MutationProvider = clear_completed_history,
        batch_plan_provider: BatchPlanProvider = plan_download_all,
    ) -> None:
        super().__init__("downloads", "Downloads")
        self.settings = settings
        self._queue_provider = queue_provider
        self._runner = runner
        self._details_provider = details_provider
        self._remove_provider = remove_provider
        self._clear_provider = clear_provider
        self._history_provider = history_provider
        self._batch_plan_provider = batch_plan_provider
        self.snapshot: DownloadQueueSnapshot | None = None
        # The songs from top to bottom. The first can be the one in the block.
        self.items: tuple[DownloadQueueItem, ...] = ()
        self.selected_index = 0
        # Every line of the list: a heading, a song's place in ``items`` or None.
        self._lines: list[str | int | None] = []
        self._now: DownloadQueueItem | None = None
        self._refresh_worker: Worker[QueueLoadOutcome] | None = None
        self._mutation_worker: Worker[QueueMutationResult] | None = None
        self._batch_plan_worker: Worker[DownloadAllPlan | DownloadAllResult] | None = None
        self._details_worker: Worker[DetailsOutcome] | None = None
        self._info: SongInfoDialog | None = None
        # The song whose progress the list last showed.
        self._shown_reference: str | None = None
        # The last result, shown until the user does something.
        self._result: tuple[str, bool] | None = None

    def compose_content(self) -> Iterable[Widget]:
        yield Static(id="downloads-now", markup=False)
        yield Static("Loading…", id="downloads-status", markup=False)
        with VerticalScroll(id="downloads-scroll"):
            yield RowList(id="downloads-list")

    def keys(self) -> Keys:
        item = self.selected_item
        keys: list[tuple[str, str]] = []
        if self._runner.running:
            keys.append(("d", "Pause"))
        elif self.snapshot is not None and self.snapshot.queued_count:
            keys.append(("d", "Download all"))
        if item is not None:
            if self._can_start(item):
                keys.append(("a", "Try again" if item.status in _FAILED else "Download"))
            if self._can_remove(item):
                keys.append(("x", "Remove"))
            keys.append(("Enter", "More for this song"))
        return (*keys, ("m", "More"))

    def more_options(self) -> list[tuple[str, str, Callable[[], None]]]:
        options: list[tuple[str, str, Callable[[], None]]] = []
        if self.snapshot is not None:
            if self.snapshot.queued_count or self.snapshot.failed_count:
                options.append(("c", "Clear waiting and failed songs", self._confirm_clear_queue))
            if self.snapshot.completed_count:
                options.append(("f", "Clear the list of finished songs", self._clear_history))
        return options

    # Reading the queue

    def on_screen_resume(self, event: ScreenResume) -> None:
        if self.snapshot is None and self._refresh_worker is None:
            self.refresh_snapshot()

    def invalidate_snapshot(self) -> None:
        self.snapshot = None
        self._refresh_worker = None

    def refresh_snapshot(self) -> None:
        self._refresh_worker = self._load_queue()

    @work(thread=True, exclusive=True, group="downloads-queue", exit_on_error=False)
    def _load_queue(self) -> QueueLoadOutcome:
        try:
            return QueueLoadOutcome(snapshot=self._queue_provider())
        except Exception as exc:
            return QueueLoadOutcome(error=str(exc) or type(exc).__name__)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        worker = event.worker
        if event.state not in {WorkerState.SUCCESS, WorkerState.ERROR}:
            return
        failed = event.state is WorkerState.ERROR
        problem = str(worker.error) if failed and worker.error else "Unknown error"
        if worker is self._mutation_worker:
            self._mutation_worker = None
            self._apply_mutation(
                QueueMutationResult(QueueMutationStatus.STORE_FAILED, f"The queue was not changed: {problem}")
                if failed else worker.result
            )
        elif worker is self._batch_plan_worker:
            self._batch_plan_worker = None
            self._apply_batch_plan(
                DownloadAllResult(DownloadBatchStatus.STORE_FAILED, f"The downloads could not be started: {problem}")
                if failed else worker.result
            )
        elif worker is self._details_worker and not failed:
            self._apply_details(worker.result)
        elif worker is self._refresh_worker:
            if self not in self.app.screen_stack:
                # Another section is showing. Read the queue again on return.
                self._refresh_worker = None
                return
            self._apply_queue(QueueLoadOutcome(error=problem) if failed else worker.result)

    def _apply_queue(self, outcome: QueueLoadOutcome) -> None:
        if outcome.error or outcome.snapshot is None:
            self._set_status(f"The queue could not be read: {outcome.error or 'Unknown error'}", error=True)
            return
        self.snapshot = outcome.snapshot
        self._group_songs()

    def _group_songs(self) -> None:
        """Sort the songs under their headings and show them."""

        if self.snapshot is None:
            return
        previous = self.selected_item.reference if self.selected_item is not None else None
        live = self._runner.activity.song
        active, broken, following, waiting = [], [], [], []
        for item in self.snapshot.items:
            if (live is not None and item.reference == live.reference) or item.status in _ACTIVE:
                active.append(item)
            elif item.status in _FAILED:
                broken.append(item)
            elif self._runner.is_lined_up(item.reference, item.song_id):
                following.append(item)
            else:
                waiting.append(item)
        self._now = next((item for item in active if live is not None and item.reference == live.reference), None)
        self._now = self._now or (active[0] if active else None)
        others = [item for item in active if item is not self._now]
        items = [self._now] if self._now is not None else []
        self._lines = []
        for heading, songs in (
            ("Also downloading", others),
            ("Needs you", broken),
            ("Next", following),
            ("Waiting", waiting),
            ("Done", self.snapshot.completed[:_MOST_DONE]),
        ):
            if songs:
                self._lines += [*([None] if self._lines else []), heading]
                self._lines += range(len(items), len(items) + len(songs))
                items += songs
        self.items = tuple(items)
        self.selected_index = next(
            (index for index, item in enumerate(items) if item.reference == previous),
            # Start below the block, which shows its song without being chosen.
            min(self.selected_index or int(self._now is not None), max(0, len(items) - 1)),
        )
        rows = self.query_one("#downloads-list", RowList)
        rows.show(len(self._lines), self._line)
        self._show_selection()
        self._show_now()
        self._show_status()

    # Drawing

    @property
    def selected_item(self) -> DownloadQueueItem | None:
        return self.items[self.selected_index] if self.items else None

    def _line(self, number: int) -> Text:
        line = self._lines[number]
        colors = self.app.theme_variables
        if line is None:
            return Text("")
        if isinstance(line, str):
            return Text().append(line, colors["bad"] if line == "Needs you" else colors["faint"])
        item = self.items[line]
        width = self.query_one("#downloads-list", RowList).size.width
        faint = colors["ink"] if line == self.selected_index else colors["faint"]
        title_width = max(12, min(44, width // 2))
        text = Text(fit(item.title, title_width - 2) + "  ", no_wrap=True)
        if item.status in _FAILED:
            return text.append(_problem(item), faint)
        text.append(fit(item.era or "", 10) + "  ", faint)
        if item.status is DownloadQueueItemStatus.COMPLETED:
            return text.append(_day(item.finished_at), faint)
        return text.append(format_size(item.expected_bytes) if item.expected_bytes else "", faint)

    def _show_now(self) -> None:
        """Draw the block with the song that is downloading."""

        block = self.query_one("#downloads-now", Static)
        item = self._now
        block.display = item is not None
        if item is None:
            return
        block.set_class(self.selected_item is item, "-picked")
        colors = self.app.theme_variables
        faint = colors["ink"] if self.selected_item is item else colors["faint"]
        activity = self._runner.activity
        live = activity.song if activity.song is not None and activity.song.reference == item.reference else None
        done, total = (live.bytes_written, live.total_bytes) if live else (item.bytes_written, item.expected_bytes)
        processing = (
            live.status is DownloadExecutionStatus.PROCESSING if live
            else item.status is DownloadQueueItemStatus.PROCESSING
        )
        # The block has no size of its own yet when it was hidden until now.
        width = max(20, block.parent.size.width - 6)
        size = f"{format_size(done)} of {format_size(total)}" if total else format_size(done) if done else ""
        title = fit(item.title, max(8, width - cell_len(size) - 2))
        length = width if processing else min(width, int(width * done / total)) if total else 0
        text = Text(title, "bold", no_wrap=True)
        text.append(" " * max(1, width - cell_len(title) - cell_len(size)))
        text.append(size + "\n", f"not bold {faint}")
        text.append("━" * length, f"not bold {colors['tint']}")
        track = colors["raised"] if self.selected_item is not item else colors["block"]
        text.append("━" * (width - length) + "\n", f"not bold {track}")
        note = "Adding lyrics" if processing else "Lyrics are added when it finishes"
        if activity.stopping:
            note += ". The rest pauses after this song."
        text.append(note, f"not bold {faint}")
        block.update(text)

    def _show_selection(self) -> None:
        rows = self.query_one("#downloads-list", RowList)
        line = self._lines.index(self.selected_index) if self.selected_index in self._lines else None
        rows.selected = line
        self.show_keys()
        if line is not None:
            self.call_after_refresh(self._scroll_to, line)

    def _scroll_to(self, line: int) -> None:
        # Keep the heading above the first song of a group in view.
        above = 1 if line and isinstance(self._lines[line - 1], str) else 0
        scroll = self.query_one("#downloads-scroll", VerticalScroll)
        scroll.scroll_to_region(
            Region(0, line - above, max(1, scroll.virtual_size.width), 1 + above),
            animate=False, immediate=True, x_axis=False,
        )

    def _show_status(self) -> None:
        if self.snapshot is None:
            return
        if self._result is not None and not self._runner.running:
            message, bad = self._result
            self._set_status(message, error=bad)
        elif not self.items:
            self._set_status("Nothing here yet. Press a on a song in Browse.")
        else:
            counts = [
                f"{count} {name}" for count, name in (
                    (self.snapshot.queued_count - (self._now is not None and self._now.status not in _ACTIVE), "waiting"),
                    (self.snapshot.failed_count, "failed"),
                    (self.snapshot.completed_count, "done"),
                ) if count
            ]
            self._set_status(" · ".join(counts) or "Downloading")

    def _set_status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#downloads-status", Static)
        status.update(message)
        status.set_class(error, "-error")

    # Keys

    def on_key(self, event: Key) -> None:
        page = max(1, self.query_one("#downloads-scroll", VerticalScroll).size.height - 1)
        moves = {
            "down": 1, "j": 1, "up": -1, "k": -1, "pagedown": page, "pageup": -page,
            "home": -len(self.items), "end": len(self.items),
        }
        actions = {
            "enter": self._open_song_menu, "a": self._start_selected, "d": self._start_or_pause, "x": self._remove_selected
        }
        if event.key in moves:
            self._select(self.selected_index + moves[event.key])
        elif event.key in actions:
            actions[event.key]()
        else:
            return
        event.prevent_default()
        event.stop()

    def _select(self, index: int) -> None:
        if not self.items:
            return
        self.selected_index = max(0, min(len(self.items) - 1, index))
        self._result = None
        self._show_selection()
        self._show_now()
        self._show_status()

    def on_click(self, event: Click) -> None:
        if event.widget is self.query_one("#downloads-now"):
            chosen: str | int | None = 0
        elif event.widget is self.query_one("#downloads-list") and event.y < len(self._lines):
            chosen = self._lines[event.y]
        else:
            return
        if isinstance(chosen, int):
            again = chosen == self.selected_index
            self._select(chosen)
            if again:
                self._open_song_menu()

    def _can_start(self, item: DownloadQueueItem) -> bool:
        if item is self._now or self._runner.is_lined_up(item.reference, item.song_id):
            return False
        return item.status in {DownloadQueueItemStatus.QUEUED, DownloadQueueItemStatus.FAILED}

    def _can_remove(self, item: DownloadQueueItem) -> bool:
        return item is not self._now and item.status in {DownloadQueueItemStatus.QUEUED, *_FAILED}

    def _open_song_menu(self) -> None:
        item = self.selected_item
        if item is None:
            return
        options = []
        if self._can_start(item):
            options.append(("a", "Try again" if item.status in _FAILED else "Download now"))
        options.append(("i", "Song info"))
        if self._can_remove(item):
            options.append(("x", "Remove from Downloads"))
        actions = {"a": self._start_selected, "i": self._show_info, "x": self._remove_selected}
        self.app.push_screen(MenuDialog(item.title, options), lambda key: actions[key]() if key else None)

    # Downloading

    def _start_selected(self) -> None:
        """Download the selected song now, or after the one that is running."""

        item = self.selected_item
        if item is None or not self._can_start(item):
            return
        running = self._runner.running
        if item.status is DownloadQueueItemStatus.FAILED:
            started = self._runner.retry(item.reference, item.title)
        elif running and item.song_id:
            started = self._runner.start_waiting([(item.reference, item.song_id)])
        else:
            started = self._runner.start_one(item.reference, item.title)
        if not started:
            self._set_status("Wait until the running download is done, then try again.")
            return
        self._result = None
        self._group_songs()

    def _start_or_pause(self) -> None:
        if self._runner.running:
            self._runner.stop_after_current()
            self._group_songs()
        elif self.snapshot is not None and self.snapshot.queued_count and self._batch_plan_worker is None:
            self._batch_plan_worker = self._plan_batch()

    @work(thread=True, exclusive=True, group="download-all-plan", exit_on_error=False)
    def _plan_batch(self) -> DownloadAllPlan | DownloadAllResult:
        return self._batch_plan_provider(self.settings)

    def _apply_batch_plan(self, result: DownloadAllPlan | DownloadAllResult) -> None:
        if isinstance(result, DownloadAllResult):
            self._set_status(result.message, error=True)
        elif not result.eligible:
            self._set_status("None of the waiting songs can be downloaded.", error=True)
        elif self._runner.start_all(result):
            self._result = None
            self._group_songs()

    def downloads_changed(self) -> None:
        """Show how far the running download is. Called by the app."""

        if self not in self.app.screen_stack:
            return
        if self.snapshot is None:
            if self._refresh_worker is None:
                self.refresh_snapshot()
            return
        song: DownloadProgress | None = self._runner.activity.song
        if song is None:
            return
        if song.reference != self._shown_reference:
            # The queue moved on to the next song, so the one before it is done.
            self._shown_reference = song.reference
            self._result = None
            self._group_songs()
            if self._refresh_worker is None or self._refresh_worker.is_finished:
                self._refresh_worker = self._load_queue()
        self._show_now()

    def download_finished(self, finished: DownloadFinished) -> None:
        """Show the result and read the queue again. Called by the app."""

        self._shown_reference = None
        if finished.message:
            self._result = (finished.message, not finished.ok)
        if self in self.app.screen_stack:
            self.refresh_snapshot()
        else:
            self.invalidate_snapshot()

    # Changing the queue

    def _remove_selected(self) -> None:
        item = self.selected_item
        if item is not None and self._can_remove(item) and self._mutation_worker is None:
            self._mutation_worker = self._mutate(self._remove_provider, item.reference)

    def _confirm_clear_queue(self) -> None:
        if self.snapshot is None:
            return
        count = self.snapshot.queued_count + self.snapshot.failed_count
        songs = "1 waiting or failed song" if count == 1 else f"{count} waiting or failed songs"
        self.app.push_screen(
            ConfirmDialog(
                "Clear Downloads", f"Remove {songs} from Downloads?\n\nMusic you already have is not touched.",
                confirm="Clear", answer=True,
            ),
            self._clear_answered,
        )

    def _clear_answered(self, confirmed: bool | None) -> None:
        if confirmed and self._mutation_worker is None:
            self._mutation_worker = self._mutate(self._clear_provider)

    def _clear_history(self) -> None:
        if self._mutation_worker is None:
            self._mutation_worker = self._mutate(self._history_provider)

    @work(thread=True, exclusive=True, group="queue-mutation", exit_on_error=False)
    def _mutate(self, provider: MutationProvider, *args: object) -> QueueMutationResult:
        return provider(*args)

    def _apply_mutation(self, result: QueueMutationResult) -> None:
        self._result = (result.message, result.status is not QueueMutationStatus.COMPLETED)
        self.refresh_snapshot()

    # Song info

    def _show_info(self) -> None:
        item = self.selected_item
        if item is None:
            return
        self._info = SongInfoDialog(item.title, _info_fields(item))
        self.app.push_screen(self._info, self._info_closed)
        self._details_worker = self._load_details(item) if item.song_id else None

    def _info_closed(self, _result: None) -> None:
        self._info = self._details_worker = None

    @work(thread=True, exclusive=True, group="download-details", exit_on_error=False)
    def _load_details(self, item: DownloadQueueItem) -> DetailsOutcome:
        return DetailsOutcome(item, self._details_provider(self.settings, item.song_id))

    def _apply_details(self, outcome: DetailsOutcome) -> None:
        if self._info is not None and outcome.details is not None:
            self._info.show(_info_fields(outcome.item, outcome.details))

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        if self.items:
            self.call_after_refresh(self._show_now)
            self.call_after_refresh(self._show_selection)


def _info_fields(item: DownloadQueueItem, song: SongDetails | None = None) -> list[tuple[str, str | None]]:
    if song is None:
        about: list[tuple[str, str | None]] = [
            ("Era", item.era), ("Category", item.category), ("Artists", item.artist),
        ]
    else:
        about = [*basic_fields(song), *main_fields(song), *long_fields(song)]
    done = item.status is DownloadQueueItemStatus.COMPLETED
    return [
        ("Problem", _problem(item) if item.status in _FAILED else None),
        ("Error", item.error if item.status in _FAILED else None),
        *about,
        ("Size", format_size(item.expected_bytes) if item.expected_bytes else None),
        ("Your file" if done else "Goes to", str(item.destination) if item.destination else None),
        ("Added", _day(item.queued_at)),
        ("Finished", _day(item.finished_at)),
        ("Site ID", item.song_id),
    ]


def _problem(item: DownloadQueueItem) -> str:
    error = " ".join((item.error or "").split())
    if "HTTP Error 404" in error:
        return "The site does not have this file"
    if "urlopen error" in error or "timed out" in error:
        return "The site did not answer"
    return ": ".join(filter(None, (item.failure_stage, error))) or "Something went wrong"


def _day(value: str | None) -> str:
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return value
    if moment.date() == datetime.now().date():
        return f"Today {moment:%H:%M}"
    return f"{moment.day} {moment:%b %Y}"
