from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

from juice_lyrics.acquisition.jobs import JobStore
from juice_lyrics.acquisition.models import AcquisitionItem, AcquisitionState
from juice_lyrics.acquisition.runner import run_job
from juice_lyrics.config.settings import Settings
from juice_lyrics.services.download_queue import (
    DownloadExecutionStatus,
    plan_download_all,
    plan_download_execution,
    recover_interrupted_downloads,
)

# Starts a real queue run in its own process and stays in the check that comes
# just before the download, until the test kills it.
_WORKER = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from juice_lyrics.acquisition import runner
    from juice_lyrics.config.settings import Settings
    from juice_lyrics.services import download_queue

    def wait(item):
        print("checking", flush=True)
        time.sleep(60)

    runner.find_duplicate = wait
    path = Path(sys.argv[1])
    plan = download_queue.plan_download_execution(Settings(), sys.argv[2], jobs_path=path).plan
    download_queue.execute_selected_download(Settings(), plan, jobs_path=path)
    """
)


def _queue(tmp_path):
    path = tmp_path / "jobs.json"
    job = JobStore(path).create(
        [AcquisitionItem("1", "Song", "https://example.invalid/song.mp3", tmp_path / "Song.mp3")]
    )
    return path, f"{job.job_id}:0"


@pytest.fixture
def running_999(tmp_path):
    path, reference = _queue(tmp_path)
    process = subprocess.Popen(
        [sys.executable, "-c", _WORKER, str(path), reference], stdout=subprocess.PIPE, text=True
    )
    try:
        assert process.stdout.readline().strip() == "checking"
        yield path, reference, process
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


def test_song_from_a_killed_run_can_be_downloaded_again(running_999):
    path, reference, process = running_999
    process.kill()
    process.wait()
    stuck = plan_download_execution(Settings(), reference, jobs_path=path)
    assert stuck.status is DownloadExecutionStatus.ALREADY_RUNNING

    assert recover_interrupted_downloads(path) == 1

    ready = plan_download_execution(Settings(), reference, jobs_path=path)
    assert ready.status is DownloadExecutionStatus.READY
    assert len(plan_download_all(Settings(), jobs_path=path).eligible) == 1


def test_a_download_running_in_another_999_is_left_alone(running_999):
    path, _reference, _process = running_999

    assert recover_interrupted_downloads(path) == 0
    assert JobStore(path).list()[0].items[0].state is AcquisitionState.CHECKING_EXISTING


def test_a_download_running_in_this_999_is_left_alone(tmp_path, monkeypatch):
    path, _reference = _queue(tmp_path)
    store = JobStore(path)
    recovered = []

    def check(item):
        recovered.append(recover_interrupted_downloads(path))
        raise RuntimeError("stop before the network")

    monkeypatch.setattr("juice_lyrics.acquisition.runner.find_duplicate", check)
    run_job(store.list()[0], store)

    assert recovered == [0]
    assert store.list()[0].items[0].state is AcquisitionState.FAILED


def test_recovery_without_a_usable_queue_does_nothing(tmp_path):
    missing = tmp_path / "missing" / "jobs.json"
    assert recover_interrupted_downloads(missing) == 0
    assert not missing.parent.exists()

    damaged = tmp_path / "jobs.json"
    damaged.write_text("not json", encoding="utf-8")
    assert recover_interrupted_downloads(damaged) == 0
    assert damaged.read_text(encoding="utf-8") == "not json"


def test_opening_the_terminal_app_recovers_the_queue(monkeypatch):
    from juice_lyrics.tui import app

    calls = []
    monkeypatch.setattr(app, "recover_interrupted_downloads", lambda: calls.append("recover"))
    monkeypatch.setattr(app.JuiceLyricsApp, "run", lambda self: calls.append("run"))

    assert app.run_tui(Settings()) == 0
    assert calls == ["recover", "run"]
