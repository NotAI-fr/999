import threading
from pathlib import Path

from juice_lyrics.config.settings import Settings
from juice_lyrics.services.download_queue import (
    DownloadAllPlan,
    DownloadAllResult,
    DownloadBatchProgress,
    DownloadBatchStatus,
    DownloadExecutionAction,
    DownloadExecutionPlan,
    DownloadExecutionResult,
    DownloadExecutionStatus,
    DownloadProgress,
    DownloadQueueItemStatus,
)
from juice_lyrics.services.download_runner import DownloadRunner


def _plan(reference="job:0"):
    return DownloadExecutionPlan(
        reference, "job", 0, "1", "Song", None, Path("Song.mp3"),
        DownloadQueueItemStatus.QUEUED, DownloadExecutionAction.START,
    )


def _ready(settings, reference):
    return DownloadExecutionResult(DownloadExecutionStatus.READY, "Ready", plan=_plan(reference))


def test_only_one_download_runs_and_its_result_arrives_after_it_ended():
    release, finished = threading.Event(), []

    def execute(settings, plan, *, progress):
        progress(DownloadProgress(plan.reference, DownloadExecutionStatus.DOWNLOADING, 25, 100))
        release.wait(5)
        return DownloadExecutionResult(DownloadExecutionStatus.COMPLETED, "Song finished downloading.")

    seen = threading.Event()
    runner = DownloadRunner(
        Settings(), plan_one=_ready, execute_one=execute, on_progress=seen.set,
        on_finished=lambda result: finished.append((result, runner.running)),
    )
    try:
        assert runner.start_one("job:0", "Song")
        assert not runner.start_one("job:1") and not runner.retry("job:1")
        assert not runner.start_all(DownloadAllPlan((_plan(),), 0, 0, 0, 0))
        assert seen.wait(5)
        assert runner.activity.song.percent == 25 and runner.activity.title == "Song"
        assert not runner.wait(0)
    finally:
        release.set()
    assert runner.wait(5)
    [(result, still_running)] = finished
    assert result.ok and result.library_changed and not still_running
    assert runner.activity.song is None


def test_a_song_that_cannot_start_or_crashes_is_reported_and_frees_the_runner():
    finished = []

    def crash(*args, **kwargs):
        raise OSError("disk full")

    refused = DownloadExecutionResult(DownloadExecutionStatus.NOT_FOUND, "This queue item no longer exists.")
    runner = DownloadRunner(
        Settings(), plan_one=lambda settings, reference: refused if reference == "gone:0" else _ready(settings, reference),
        execute_one=crash, on_finished=finished.append,
    )
    for reference in ("gone:0", "job:0"):
        assert runner.start_one(reference) and runner.wait(5)
    assert [result.ok for result in finished] == [False, False]
    assert finished[0].message == "This queue item no longer exists." and not finished[0].library_changed
    assert "disk full" in finished[1].message


def test_stopping_the_queue_does_not_carry_over_to_the_next_run():
    started, stops = threading.Event(), []

    def execute_all(settings, plan, *, progress, should_stop):
        progress(DownloadBatchProgress(1, 2, "Song", DownloadProgress("job:0", DownloadExecutionStatus.DOWNLOADING, 5, 10)))
        started.set()
        if not stops:
            while not should_stop():
                pass
        stops.append(should_stop())
        return DownloadAllResult(DownloadBatchStatus.COMPLETED, "done")

    runner = DownloadRunner(Settings(), execute_all=execute_all)
    plan = DownloadAllPlan((_plan(), _plan("job:1")), 0, 0, 0, 0)
    assert not runner.stop_after_current()
    assert runner.start_all(plan) and started.wait(5)
    activity = runner.activity
    assert (activity.position, activity.total, activity.song.percent, activity.is_batch) == (1, 2, 50, True)
    assert runner.stop_after_current() and runner.wait(5)
    assert runner.start_all(plan) and runner.wait(5)
    assert stops == [True, False]
