"""Run downloads in the background, on behalf of any screen or front end.

One runner owns the only running download, so it carries on whatever the user is
looking at. This knows nothing about screens. ``on_progress`` and
``on_finished`` are called on the download thread: a front end hands them over
to its own thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from ..config.settings import Settings
from .download_queue import (
    DownloadAllPlan,
    DownloadAllResult,
    DownloadBatchProgress,
    DownloadBatchStatus,
    DownloadExecutionResult,
    DownloadExecutionStatus,
    DownloadProgress,
    DownloadRetryResult,
    DownloadRetryStatus,
    batch_message,
    execute_download_all,
    execute_selected_download,
    execute_selected_retry,
    plan_download_all,
    plan_download_execution,
    plan_download_retry,
)


@dataclass(frozen=True, slots=True)
class DownloadActivity:
    """What is being downloaded right now."""

    running: bool = False
    stopping: bool = False
    # Which song this is, counted from 1, and how many were asked for.
    position: int = 0
    total: int = 0
    title: str = ""
    # The song's place in the queue and its bytes; None before the first song.
    song: DownloadProgress | None = None
    # The whole queue rather than one chosen song.
    is_batch: bool = False


@dataclass(frozen=True, slots=True)
class DownloadFinished:
    ok: bool
    message: str
    # Whether songs may have been added to the library.
    library_changed: bool = False
    completed: int = 0
    failed: int = 0
    skipped: int = 0


# A job in the queue, and the song in it or None for every song it has.
_Added = tuple[str, str | None]


class DownloadRunner:
    def __init__(
        self,
        settings: Settings,
        *,
        plan_one: Callable[..., DownloadExecutionResult] = plan_download_execution,
        execute_one: Callable[..., DownloadExecutionResult] = execute_selected_download,
        plan_retry: Callable[..., DownloadRetryResult] = plan_download_retry,
        execute_retry: Callable[..., DownloadRetryResult] = execute_selected_retry,
        plan_all: Callable[..., DownloadAllPlan | DownloadAllResult] = plan_download_all,
        execute_all: Callable[..., DownloadAllResult] = execute_download_all,
        on_progress: Callable[[], None] | None = None,
        on_finished: Callable[[DownloadFinished], None] | None = None,
    ) -> None:
        self._settings = settings
        self._plan_one = plan_one
        self._execute_one = execute_one
        self._plan_retry = plan_retry
        self._execute_retry = execute_retry
        self._plan_all = plan_all
        self._execute_all = execute_all
        self._on_progress = on_progress
        self._on_finished = on_finished
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._activity = DownloadActivity()
        # Songs to download after the ones that are running.
        self._waiting: list[_Added] = []
        # Those, and the ones that are running.
        self._lined_up: set[_Added] = set()
        self._done = 0

    @property
    def activity(self) -> DownloadActivity:
        with self._lock:
            return self._activity

    @property
    def running(self) -> bool:
        return self.activity.running

    def start_all(self, plan: DownloadAllPlan) -> bool:
        """Download the planned songs in order. False when a download is running."""

        return self._start(lambda: self._run_all(plan), total=len(plan.eligible),
                           lined_up=[(song.job_id, None) for song in plan.eligible])

    def add(self, references: Iterable[str]) -> None:
        """Download these queued songs now, or right after the running ones."""

        # Songs that were added together share a job. Matching on that instead of
        # the position also works after another song of the queue was removed.
        self._line_up([(reference.rpartition(":")[0], None) for reference in references])

    def start_waiting(self, songs: Iterable[tuple[str, str]]) -> bool:
        """Start songs that were queued for later, given as (reference, song ID).

        Unlike ``add`` this leaves the songs they were queued with alone. False
        when they were already in line, or the queue is stopping.
        """

        return self._line_up([(reference.rpartition(":")[0], song_id) for reference, song_id in songs])

    def is_lined_up(self, reference: str, song_id: str | None) -> bool:
        """Whether this song downloads by itself, now or after the others."""

        job = reference.rpartition(":")[0]
        with self._lock:
            return self._activity.running and not self._stop.is_set() and bool(
                {(job, song_id), (job, None)} & self._lined_up
            )

    def _line_up(self, added: list[_Added]) -> bool:
        with self._lock:
            if self._activity.running:
                added = [(job, song) for job, song in added if not {(job, song), (job, None)} & self._lined_up]
                if not added or self._stop.is_set():
                    return False  # stopping: the songs stay queued like the rest
                self._waiting.extend(added)
                self._lined_up.update(added)
                self._activity = replace(
                    self._activity, total=self._activity.total + len(added), is_batch=True
                )
                return True
        return bool(added) and self._start(lambda: self._run_added(added), total=len(added), lined_up=added)

    def start_one(self, reference: str, title: str = "") -> bool:
        return self._start(lambda: self._run_one(reference), reference, title)

    def retry(self, reference: str, title: str = "") -> bool:
        return self._start(lambda: self._run_retry(reference), reference, title)

    def stop_after_current(self) -> bool:
        """Let the current song finish; the rest of the queue keeps waiting."""

        with self._lock:
            if not self._activity.running:
                return False
            self._stop.set()
            self._activity = replace(self._activity, stopping=True)
            return True

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the running download. False when it is still going."""

        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _start(
        self, run: Callable[[], DownloadFinished], reference: str | None = None, title: str = "", total: int = 1,
        lined_up: Iterable[_Added] = (),
    ) -> bool:
        song = None if reference is None else DownloadProgress(reference, DownloadExecutionStatus.DOWNLOADING)
        with self._lock:
            if self._activity.running:
                return False
            self._stop.clear()
            self._waiting.clear()
            self._lined_up = set(lined_up)
            self._done = 0
            self._activity = DownloadActivity(
                running=True,
                position=0 if song is None else 1,
                total=total,
                title=title,
                song=song,
                is_batch=song is None,
            )
            # Not a daemon: Python waits for it on exit, so closing the app
            # cannot cut off a song while its lyrics are being written.
            self._thread = threading.Thread(target=self._work, args=(run,), name="999-downloads")
            try:
                self._thread.start()
            except RuntimeError:
                self._thread = None
                self._activity = DownloadActivity()
                raise
        return True

    def _work(self, run: Callable[[], DownloadFinished]) -> None:
        results: list[DownloadFinished] = []
        while True:
            try:
                results.append(run())
            except Exception as exc:
                results.append(DownloadFinished(
                    False, f"Download failed safely: {exc or type(exc).__name__}", library_changed=True
                ))
            with self._lock:
                added, self._waiting = self._waiting, []
                stopped = self._stop.is_set()
                if stopped or not added:
                    # In one step with the check, so no added song is missed.
                    self._activity = DownloadActivity()
                    break
                self._done = self._activity.total - len(added)
            run = partial(self._run_added, added)
        if self._on_finished is not None:
            self._on_finished(_together(results, stopped=stopped))

    def _run_all(self, plan: DownloadAllPlan) -> DownloadFinished:
        result = self._execute_all(
            self._settings, plan, progress=self._batch_progress, should_stop=self._stop.is_set
        )
        return DownloadFinished(
            result.status is DownloadBatchStatus.COMPLETED,
            result.message,
            True,
            result.completed_count,
            result.failed_count,
            result.skipped_count,
        )

    def _run_added(self, added: list[_Added]) -> DownloadFinished:
        planned = self._plan_all(self._settings)
        if isinstance(planned, DownloadAllResult):
            return DownloadFinished(False, planned.message)
        eligible = tuple(
            song for song in planned.eligible if {(song.job_id, None), (song.job_id, song.song_id)} & set(added)
        )
        return self._run_all(replace(planned, eligible=eligible)) if eligible else DownloadFinished(True, "")

    def _run_one(self, reference: str) -> DownloadFinished:
        planned = self._plan_one(self._settings, reference)
        if planned.status is not DownloadExecutionStatus.READY or planned.plan is None:
            return DownloadFinished(False, _with_error(planned))
        result = self._execute_one(self._settings, planned.plan, progress=self._song_progress)
        ok = result.status is DownloadExecutionStatus.COMPLETED
        return DownloadFinished(ok, result.message if ok else _with_error(result), ok, int(ok), int(not ok))

    def _run_retry(self, reference: str) -> DownloadFinished:
        planned = self._plan_retry(self._settings, reference)
        if planned.status is not DownloadRetryStatus.READY or planned.plan is None:
            return DownloadFinished(False, _with_error(planned))
        result = self._execute_retry(self._settings, planned.plan, progress=self._song_progress)
        ok = result.status is DownloadRetryStatus.COMPLETED
        return DownloadFinished(ok, result.message if ok else _with_error(result), ok, int(ok), int(not ok))

    def _batch_progress(self, progress: DownloadBatchProgress) -> None:
        self._update(
            position=self._done + progress.position,
            title=progress.title,
            song=progress.song,
        )

    def _song_progress(self, progress: DownloadProgress) -> None:
        self._update(song=progress)

    def _update(self, **changes: Any) -> None:
        with self._lock:
            self._activity = replace(self._activity, **changes)
        if self._on_progress is not None:
            self._on_progress()


def _together(results: list[DownloadFinished], *, stopped: bool) -> DownloadFinished:
    if len(results) == 1:
        return results[0]
    completed, failed, skipped = (
        sum(getattr(result, name) for result in results) for name in ("completed", "failed", "skipped")
    )
    return DownloadFinished(
        all(result.ok for result in results),
        batch_message(completed, failed, skipped, stopped=stopped),
        any(result.library_changed for result in results),
        completed,
        failed,
        skipped,
    )


def _with_error(result: DownloadExecutionResult | DownloadRetryResult) -> str:
    return f"{result.message}: {result.error}" if result.error else result.message
