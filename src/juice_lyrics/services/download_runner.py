"""Run downloads in the background, on behalf of any screen or front end.

One runner owns the only running download, so it carries on whatever the user is
looking at. This knows nothing about screens. ``on_progress`` and
``on_finished`` are called on the download thread: a front end hands them over
to its own thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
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
    execute_download_all,
    execute_selected_download,
    execute_selected_retry,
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


class DownloadRunner:
    def __init__(
        self,
        settings: Settings,
        *,
        plan_one: Callable[..., DownloadExecutionResult] = plan_download_execution,
        execute_one: Callable[..., DownloadExecutionResult] = execute_selected_download,
        plan_retry: Callable[..., DownloadRetryResult] = plan_download_retry,
        execute_retry: Callable[..., DownloadRetryResult] = execute_selected_retry,
        execute_all: Callable[..., DownloadAllResult] = execute_download_all,
        on_progress: Callable[[], None] | None = None,
        on_finished: Callable[[DownloadFinished], None] | None = None,
    ) -> None:
        self._settings = settings
        self._plan_one = plan_one
        self._execute_one = execute_one
        self._plan_retry = plan_retry
        self._execute_retry = execute_retry
        self._execute_all = execute_all
        self._on_progress = on_progress
        self._on_finished = on_finished
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._activity = DownloadActivity()

    @property
    def activity(self) -> DownloadActivity:
        with self._lock:
            return self._activity

    @property
    def running(self) -> bool:
        return self.activity.running

    def start_all(self, plan: DownloadAllPlan) -> bool:
        """Download the planned songs in order. False when a download is running."""

        return self._start(lambda: self._run_all(plan), total=len(plan.eligible))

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
        self, run: Callable[[], DownloadFinished], reference: str | None = None, title: str = "", total: int = 1
    ) -> bool:
        song = None if reference is None else DownloadProgress(reference, DownloadExecutionStatus.DOWNLOADING)
        with self._lock:
            if self._activity.running:
                return False
            self._stop.clear()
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
        try:
            finished = run()
        except Exception as exc:
            finished = DownloadFinished(
                False, f"Download failed safely: {exc or type(exc).__name__}", library_changed=True
            )
        with self._lock:
            self._activity = DownloadActivity()
        if self._on_finished is not None:
            self._on_finished(finished)

    def _run_all(self, plan: DownloadAllPlan) -> DownloadFinished:
        result = self._execute_all(
            self._settings, plan, progress=self._batch_progress, should_stop=self._stop.is_set
        )
        return DownloadFinished(result.status is DownloadBatchStatus.COMPLETED, result.message, True)

    def _run_one(self, reference: str) -> DownloadFinished:
        planned = self._plan_one(self._settings, reference)
        if planned.status is not DownloadExecutionStatus.READY or planned.plan is None:
            return DownloadFinished(False, _with_error(planned))
        result = self._execute_one(self._settings, planned.plan, progress=self._song_progress)
        ok = result.status is DownloadExecutionStatus.COMPLETED
        return DownloadFinished(ok, result.message if ok else _with_error(result), ok)

    def _run_retry(self, reference: str) -> DownloadFinished:
        planned = self._plan_retry(self._settings, reference)
        if planned.status is not DownloadRetryStatus.READY or planned.plan is None:
            return DownloadFinished(False, _with_error(planned))
        result = self._execute_retry(self._settings, planned.plan, progress=self._song_progress)
        ok = result.status is DownloadRetryStatus.COMPLETED
        return DownloadFinished(ok, result.message if ok else _with_error(result), ok)

    def _batch_progress(self, progress: DownloadBatchProgress) -> None:
        self._update(position=progress.position, total=progress.total, title=progress.title, song=progress.song)

    def _song_progress(self, progress: DownloadProgress) -> None:
        self._update(song=progress)

    def _update(self, **changes: Any) -> None:
        with self._lock:
            self._activity = replace(self._activity, **changes)
        if self._on_progress is not None:
            self._on_progress()


def _with_error(result: DownloadExecutionResult | DownloadRetryResult) -> str:
    return f"{result.message}: {result.error}" if result.error else result.message
