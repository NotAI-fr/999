import asyncio
from dataclasses import replace
from pathlib import Path
import sys
from threading import Event
from time import sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console
from textual.containers import VerticalScroll
from textual.widgets import Static

from juice_lyrics.config.settings import Settings
from juice_lyrics.services.catalogue import LyricAvailability, SongDetails
from juice_lyrics.services import (
    CatalogueFilterMetadata,
    DownloadExecutionAction,
    DownloadExecutionPlan,
    DownloadExecutionResult,
    DownloadExecutionStatus,
    DownloadAllPlan,
    DownloadAllResult,
    DownloadBatchStatus,
    DownloadProgress,
    DownloadQueueItemStatus,
    LibraryStatus,
    QueueFailureStage,
    QueueItem,
    QueueJob,
    QueueSnapshot,
    QueueStatus,
    QueueMutationResult,
    QueueMutationStatus,
)
from juice_lyrics.services.download_queue import DownloadBatchProgress, DownloadRetryAction, DownloadRetryPlan, DownloadRetryResult, DownloadRetryStatus
from juice_lyrics.tui import JuiceLyricsApp


_ACTIVE = {
    QueueStatus.CHECKING_EXISTING,
    QueueStatus.DOWNLOADING,
    QueueStatus.VALIDATING,
    QueueStatus.POST_PROCESSING,
}


def _item(
    tmp_path: Path,
    title: str,
    status: QueueStatus,
    *,
    failure_stage: QueueFailureStage | None = None,
    error: str | None = None,
    postprocessing_retryable: bool = False,
) -> QueueItem:
    return QueueItem(
        title=title,
        destination=tmp_path / f"{title}.mp3",
        status=status,
        stored_state=status.value,
        bytes_written=100 if status in {QueueStatus.COMPLETED, QueueStatus.FAILED} else 25,
        expected_bytes=100,
        resumed=False,
        error=error,
        retryable=status not in {QueueStatus.COMPLETED, QueueStatus.SKIPPED, QueueStatus.UNKNOWN},
        failure_stage=failure_stage,
        postprocessing_retryable=postprocessing_retryable,
    )


def _job(
    number: int,
    job_id: str,
    items: tuple[QueueItem, ...],
    *,
    created_at: str = "2026-08-30T12:00:00+00:00",
) -> QueueJob:
    statuses = tuple(item.status for item in items)
    if QueueStatus.FAILED in statuses:
        status = QueueStatus.FAILED
    elif statuses and all(value in {QueueStatus.COMPLETED, QueueStatus.SKIPPED} for value in statuses):
        status = QueueStatus.COMPLETED
    elif any(value in _ACTIVE for value in statuses):
        status = next(value for value in statuses if value in _ACTIVE)
    elif not statuses:
        status = QueueStatus.COMPLETED
    else:
        status = QueueStatus.PENDING
    completed = sum(value in {QueueStatus.COMPLETED, QueueStatus.SKIPPED} for value in statuses)
    return QueueJob(
        display_number=number,
        job_id=job_id,
        label=items[0].title if len(items) == 1 else f"{items[0].title} + {len(items) - 1} more" if items else "Untitled job",
        created_at=created_at,
        destination=items[0].destination if len(items) == 1 else None,
        total_item_count=len(items),
        pending_item_count=sum(value in {QueueStatus.PENDING, QueueStatus.UNKNOWN} for value in statuses),
        active_item_count=sum(value in _ACTIVE for value in statuses),
        completed_item_count=completed,
        failed_item_count=sum(value is QueueStatus.FAILED for value in statuses),
        status=status,
        stored_state=status.value,
        retryable=any(item.retryable for item in items),
        deletion_allowed=not any(value in _ACTIVE for value in statuses),
        items=items,
        updated_at="2026-08-30T12:05:00+00:00",
    )


def _snapshot(*jobs: QueueJob) -> QueueSnapshot:
    return QueueSnapshot(
        jobs=jobs,
        total_job_count=len(jobs),
        active_job_count=sum(job.status in _ACTIVE for job in jobs),
        pending_job_count=sum(job.status in {QueueStatus.PENDING, QueueStatus.UNKNOWN} for job in jobs),
        completed_job_count=sum(job.status is QueueStatus.COMPLETED for job in jobs),
        failed_job_count=sum(job.status is QueueStatus.FAILED for job in jobs),
    )


def _app(tmp_path: Path, provider, *, plan=None, execute=None, batch_plan=None, batch_execute=None, history=None) -> JuiceLyricsApp:
    empty = _snapshot()
    plan = plan or (lambda settings, reference: DownloadExecutionResult(
        DownloadExecutionStatus.NOT_ELIGIBLE,
        "Not eligible",
    ))
    execute = execute or (lambda settings, plan, **kwargs: DownloadExecutionResult(
        DownloadExecutionStatus.FAILED,
        "Execution provider was not configured",
        plan=plan,
    ))
    return JuiceLyricsApp(
        Settings(music_dir=tmp_path / "music"),
        library_status_provider=lambda settings: LibraryStatus(
            settings.music_dir, 0, 0, 0, 0, 0, 0, 0, ()
        ),
        queue_snapshot_provider=lambda: empty,
        downloads_queue_provider=provider,
        download_plan_provider=plan,
        download_execution_provider=execute,
        download_all_plan_provider=batch_plan or (lambda settings: DownloadAllPlan((), 0, 0, 0, 0)),
        download_all_execution_provider=batch_execute or (lambda settings, plan, **kwargs: DownloadAllResult(DownloadBatchStatus.COMPLETED, "Download all finished")),
        queue_history_provider=history or (lambda: None),
        catalogue_filters_provider=lambda *args, **kwargs: CatalogueFilterMetadata((), ()),
    )


def _text(app: JuiceLyricsApp, selector: str) -> str:
    widget = app.query_one(selector)
    content = getattr(widget, "content", None)
    if content is None:
        content = getattr(widget, "renderable", None)
    # Static.render() returns a RichVisual whose repr is truncated, so read the
    # widget's content directly to get the full plain text.
    return str(content) if content is not None else str(widget.render())


def _execution_plan(tmp_path: Path, reference: str, title: str = "Queued Song"):
    return DownloadExecutionPlan(
        reference=reference,
        job_id=reference.rpartition(":")[0],
        item_index=int(reference.rpartition(":")[2]),
        song_id="94902",
        title=title,
        artist="Juice WRLD",
        destination=tmp_path / f"{title}.mp3",
        current_status=DownloadQueueItemStatus.QUEUED,
        action=DownloadExecutionAction.START,
    )


def _info(app: JuiceLyricsApp) -> str:
    console = Console(width=200, color_system=None)
    with console.capture() as shown:
        console.print(app.screen.query_one("#song-info-fields", Static).renderable)
    return shown.get()


async def _until(pilot, ready) -> None:
    for _ in range(150):
        if ready():
            return
        await pilot.pause(0.02)
    raise AssertionError("nothing happened")


async def _open_downloads(app: JuiceLyricsApp, pilot):
    await pilot.press("4")
    await pilot.pause()
    worker = app.screen._refresh_worker
    if worker is not None:
        await worker.wait()
        await pilot.pause()
    return app.screen


def test_downloads_replaces_placeholder_and_renders_empty_and_error_states(tmp_path):
    async def empty_scenario():
        app = _app(tmp_path, _snapshot)
        async with app.run_test() as pilot:
            screen = await _open_downloads(app, pilot)
            assert screen.__class__.__name__ == "DownloadsScreen"
            assert "Nothing here yet" in _text(app, "#downloads-status")
            assert not app.query_one("#downloads-now").display

    async def error_scenario():
        app = _app(
            tmp_path,
            lambda: (_ for _ in ()).throw(RuntimeError("job store is malformed")),
        )
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            assert "The queue could not be read: job store is malformed" in _text(app, "#downloads-status")
            assert app.screen.id == "screen-downloads"

    async def empty_job_scenario():
        empty_job = _job(1, "empty-job", ())
        app = _app(tmp_path, lambda: _snapshot(empty_job))
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            assert "Nothing here yet" in _text(app, "#downloads-status")

    asyncio.run(empty_scenario())
    asyncio.run(error_scenario())
    asyncio.run(empty_job_scenario())


def test_slow_queue_loading_does_not_block_navigation_or_quit(tmp_path):
    started = Event()
    release = Event()

    def provider():
        started.set()
        release.wait(timeout=5)
        return _snapshot()

    async def navigation_scenario():
        app = _app(tmp_path, provider)
        async with app.run_test() as pilot:
            await pilot.press("4")
            await asyncio.to_thread(started.wait, 2)
            assert "Loading" in _text(app, "#downloads-status")
            downloads = app.screen
            worker = downloads._refresh_worker
            await pilot.press("2")
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            release.set()
            await worker.wait()
            await pilot.pause()
            assert downloads._refresh_worker is None
            await pilot.press("4")
            await pilot.pause()
            assert app.screen.id == "screen-downloads"
            assert downloads._refresh_worker is not None
            await downloads._refresh_worker.wait()

    async def quit_scenario():
        quit_started = Event()
        quit_release = Event()

        def quit_provider():
            quit_started.set()
            quit_release.wait(timeout=5)
            return _snapshot()

        app = _app(tmp_path, quit_provider)
        async with app.run_test() as pilot:
            await pilot.press("4")
            await asyncio.to_thread(quit_started.wait, 2)
            await pilot.press("q")
            assert not app.is_running
            quit_release.set()

    try:
        asyncio.run(navigation_scenario())
        asyncio.run(quit_scenario())
    finally:
        release.set()


def test_queue_totals_order_navigation_details_failures_and_retry_information(tmp_path):
    queued = _job(1, "queued-id", (_item(tmp_path, "Queued Song", QueueStatus.PENDING),))
    active = _job(2, "active-id", (_item(tmp_path, "Active Song", QueueStatus.DOWNLOADING),))
    completed = _job(3, "complete-id", (_item(tmp_path, "Done Song", QueueStatus.COMPLETED),))
    failed = _job(
        4,
        "failed-id",
        (
            _item(tmp_path, "Finished Track", QueueStatus.COMPLETED),
            _item(
                tmp_path,
                "Lyrics Track",
                QueueStatus.FAILED,
                failure_stage=QueueFailureStage.LYRICS,
                error="Audio downloaded\nlyrics verification failed",
                postprocessing_retryable=True,
            ),
            _item(
                tmp_path,
                "Transport Track",
                QueueStatus.FAILED,
                failure_stage=QueueFailureStage.TRANSPORT,
                error="connection reset",
            ),
            _item(
                tmp_path,
                "Validation Track",
                QueueStatus.FAILED,
                failure_stage=QueueFailureStage.VALIDATION,
                error="size mismatch",
            ),
            _item(
                tmp_path,
                "LRC Track",
                QueueStatus.FAILED,
                failure_stage=QueueFailureStage.LRC,
                error="lyrics directory unavailable",
            ),
            _item(
                tmp_path,
                "State Track",
                QueueStatus.FAILED,
                failure_stage=QueueFailureStage.STATE,
                error="state file unavailable",
            ),
        ),
    )

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(queued, active, completed, failed))
        async with app.run_test(size=(100, 30)) as pilot:
            await _open_downloads(app, pilot)
            assert _text(app, "#downloads-status") == "1 waiting · 5 failed · 2 done"
            assert "Active Song" in _text(app, "#downloads-now")
            rows = _text(app, "#downloads-list")
            order = [rows.index(text) for text in ("Needs you", "Lyrics Track", "Waiting", "Queued Song", "Done", "Done Song")]
            assert order == sorted(order)
            assert "Active Song" not in rows and "failed-id" not in rows
            assert "Library update failed: state file unavailable" in rows

            assert app.screen.selected_item.title == "Lyrics Track"
            await pilot.press("j")
            assert app.screen.selected_item.title == "Transport Track"
            await pilot.press("up", "k")
            assert app.screen.selected_item.title == "Active Song"
            await pilot.press("end")
            assert app.screen.selected_item.title in {"Done Song", "Finished Track"}
            await pilot.press("home", "down", "enter", "i")
            await pilot.pause()
            assert "Audio downloaded lyrics verification failed" in _info(app)

    asyncio.run(scenario())


def test_a_long_queue_scrolls_at_80x24(tmp_path):
    tracks = tuple(_item(tmp_path, f"Track {index}", QueueStatus.PENDING) for index in range(1, 41))

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(_job(1, "job", tracks)))
        async with app.run_test(size=(80, 24)) as pilot:
            await _open_downloads(app, pilot)
            scroll = app.query_one("#downloads-scroll", VerticalScroll)
            assert scroll.size.height >= 5 and scroll.max_scroll_y > 0
            await pilot.press("end")
            await pilot.pause()
            assert app.screen.selected_item.title == "Track 40"
            assert scroll.scroll_y <= 40 < scroll.scroll_y + scroll.size.height
            await pilot.press("pageup")
            assert app.screen.selected_index < 39
            await pilot.press("home")
            await pilot.pause()
            # The heading comes back into view with the first song.
            assert scroll.scroll_y == 0

    asyncio.run(scenario())


def test_the_key_line_and_menu_only_offer_what_is_possible(tmp_path):
    jobs = (
        _job(1, "queued", (_item(tmp_path, "Queued", QueueStatus.PENDING),)),
        _job(2, "failed", (_item(tmp_path, "Failed", QueueStatus.FAILED, failure_stage=QueueFailureStage.TRANSPORT),)),
        _job(3, "done", (_item(tmp_path, "Finished", QueueStatus.COMPLETED),)),
    )

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(*jobs))
        async with app.run_test(size=(120, 40)) as pilot:
            screen = await _open_downloads(app, pilot)
            offered = {}
            for _ in range(3):
                await pilot.press("enter")
                offered[screen.selected_item.title] = [key for key, _ in app.screen._options]
                await pilot.press("escape", "down")
            assert offered == {"Failed": ["a", "i", "x"], "Queued": ["a", "i", "x"], "Finished": ["i"]}
            assert dict(screen.keys())["d"] == "Download all" and "x" not in dict(screen.keys())
            await pilot.press("home")
            assert dict(screen.keys())["a"] == "Try again"
            await pilot.press("m")
            assert [key for key, _ in app.screen._options][:2] == ["c", "f"]
            await pilot.press("escape", "question_mark")
            assert "pause after the current song" in _text(app, "#help-content")

    asyncio.run(scenario())


def test_d_downloads_everything_that_waits_and_nothing_twice(tmp_path):
    queued = _job(1, "one-song", (_item(tmp_path, "Only Song", QueueStatus.PENDING),))
    plan = DownloadAllPlan((_execution_plan(tmp_path, "one-song:0", "Only Song"),), 0, 0, 0, 0)
    calls = []

    def execute(settings, batch, **kwargs):
        calls.append(len(batch.eligible))
        return DownloadAllResult(DownloadBatchStatus.COMPLETED, "Downloaded 1 song", 1)

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(queued), batch_plan=lambda settings: plan, batch_execute=execute)
        async with app.run_test() as pilot:
            screen = await _open_downloads(app, pilot)
            await pilot.press("d")
            await _until(pilot, lambda: "Downloaded 1 song" in _text(app, "#downloads-status"))
            assert calls == [1] and app.screen is screen

    asyncio.run(scenario())


def test_clear_history_is_immediate_and_preserves_downloaded_files(tmp_path):
    completed = _job(1, "history", (_item(tmp_path, "Finished", QueueStatus.COMPLETED),))
    snapshots = [_snapshot(completed), _snapshot(completed), _snapshot()]  # Home reads the queue first.
    calls = []
    audio = tmp_path / "Finished.mp3"
    lrc = tmp_path / "Finished.lrc"
    audio.write_bytes(b"audio")
    lrc.write_text("lyrics", encoding="utf-8")

    def provider():
        return snapshots[0] if len(snapshots) == 1 else snapshots.pop(0)

    def clear_history():
        calls.append("clear")
        return QueueMutationResult(QueueMutationStatus.COMPLETED, "Cleared 1 completed history entry.", removed_count=1)

    async def scenario():
        app = _app(tmp_path, provider, history=clear_history)
        async with app.run_test(size=(80, 24)) as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("m", "f"); await pilot.pause()
            await pilot.pause(0.2)
            assert app.screen.id == "screen-downloads"
            assert calls == ["clear"]
            assert audio.read_bytes() == b"audio"
            assert lrc.read_text(encoding="utf-8") == "lyrics"

    asyncio.run(scenario())


def test_clear_history_does_not_need_confirmation_keys(tmp_path):
    completed = _job(1, "history", (_item(tmp_path, "Finished", QueueStatus.COMPLETED),))

    async def confirm_scenario():
        calls = []
        def clear():
            calls.append("clear")
            return QueueMutationResult(QueueMutationStatus.COMPLETED, "Cleared history", removed_count=1)
        app = _app(tmp_path, lambda: _snapshot(completed), history=clear)
        async with app.run_test(size=(80, 24)) as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("m", "f"); await pilot.pause(0.2)
            assert calls == ["clear"]

    asyncio.run(confirm_scenario())


def test_refresh_preserves_or_safely_replaces_selection(tmp_path):
    first = _job(1, "first", (_item(tmp_path, "First", QueueStatus.PENDING),))
    keep = _job(2, "keep", (_item(tmp_path, "Keep", QueueStatus.PENDING),))
    replacement = _job(1, "replacement", (_item(tmp_path, "Replacement", QueueStatus.COMPLETED),))
    # Home reads the queue first.
    responses = [_snapshot(first, keep), _snapshot(first, keep), _snapshot(keep, replacement), _snapshot(replacement)]

    def provider():
        return responses.pop(0)

    async def scenario():
        app = _app(tmp_path, provider)
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("down")
            assert app.screen.selected_item.title == "Keep"

            await pilot.press("r")
            await app.screen._refresh_worker.wait()
            await pilot.pause()
            assert app.screen.selected_item.title == "Keep"

            await pilot.press("r")
            await app.screen._refresh_worker.wait()
            await pilot.pause()
            assert app.screen.selected_item.title == "Replacement"

    asyncio.run(scenario())


def test_newer_refresh_supersedes_stale_queue_result(tmp_path):
    stale_started = Event()
    release_stale = Event()
    calls = 0
    initial = _job(1, "initial", (_item(tmp_path, "Initial", QueueStatus.PENDING),))
    stale = _job(1, "stale", (_item(tmp_path, "Stale", QueueStatus.FAILED),))
    fresh = _job(1, "fresh", (_item(tmp_path, "Fresh", QueueStatus.COMPLETED),))

    def provider():
        nonlocal calls
        calls += 1
        if calls == 1:
            return _snapshot(initial)
        if calls == 2:
            stale_started.set()
            release_stale.wait(timeout=5)
            return _snapshot(stale)
        return _snapshot(fresh)

    async def scenario():
        app = _app(tmp_path, provider)
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("r")
            await asyncio.to_thread(stale_started.wait, 2)
            await pilot.press("r")
            current = app.screen._refresh_worker
            await current.wait()
            await pilot.pause()
            assert app.screen.selected_item.title == "Fresh"
            release_stale.set()
            await pilot.pause()
            assert "Stale" not in _text(app, "#downloads-list")

    try:
        asyncio.run(scenario())
    finally:
        release_stale.set()


def test_downloads_screen_is_read_only_and_uses_no_live_dependencies(tmp_path, monkeypatch):
    import juice_lyrics.acquisition.downloader as downloader
    import juice_lyrics.acquisition.jobs as jobs_module
    import juice_lyrics.acquisition.runner as runner

    def mutation(*args, **kwargs):
        raise AssertionError("queue mutation attempted")

    monkeypatch.setattr(downloader, "download_to", mutation)
    monkeypatch.setattr(runner, "run_job", mutation)
    monkeypatch.setattr(jobs_module.JobStore, "save", mutation)
    monkeypatch.setattr(jobs_module.JobStore, "create", mutation)
    monkeypatch.setattr(jobs_module.JobStore, "delete", mutation)
    view = _job(1, "read-only", (_item(tmp_path, "Read Only", QueueStatus.PENDING),))

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(view))
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("down", "up", "enter", "pagedown", "escape", "r")
            await app.screen._refresh_worker.wait()
            await pilot.pause()

    asyncio.run(scenario())
    assert not list(tmp_path.rglob("*.json"))
    assert not list(tmp_path.rglob("*.part"))
    assert not list(tmp_path.rglob("*.lrc"))
    assert not list(tmp_path.rglob("*.mp3"))


def test_download_selected_starts_without_confirmation(tmp_path):
    queued = _job(1, "queue-record", (_item(tmp_path, "Queued Song", QueueStatus.PENDING),))
    plan_calls = []
    execution_calls = []

    def planner(settings, reference):
        plan_calls.append(reference)
        plan = _execution_plan(tmp_path, reference)
        return DownloadExecutionResult(DownloadExecutionStatus.READY, "Ready", plan=plan)

    def execute(*args, **kwargs):
        execution_calls.append(args)
        return DownloadExecutionResult(DownloadExecutionStatus.COMPLETED, "finished")

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(queued), plan=planner, execute=execute)
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("a")
            await pilot.pause(0.2)
            assert app.screen.id == "screen-downloads"
            assert len(execution_calls) == 1
            assert len(plan_calls) == 1

    asyncio.run(scenario())


def test_retry_failed_song_runs_once_without_confirmation(tmp_path):
    failed = _job(1, "retry-job", (_item(tmp_path, "Broken Song", QueueStatus.FAILED, failure_stage=QueueFailureStage.TRANSPORT, error="network"),))
    calls = []
    plan = DownloadRetryPlan("retry-job:0", "retry-job", 0, "id", "Broken Song", tmp_path / "Broken Song.mp3", "Download failed", DownloadRetryAction.DOWNLOAD_AGAIN)
    def planner(settings, reference):
        return DownloadRetryResult(DownloadRetryStatus.READY, "Ready", plan=plan)
    def executor(settings, retry_plan, **kwargs):
        calls.append(retry_plan.reference)
        return DownloadRetryResult(DownloadRetryStatus.COMPLETED, "Broken Song finished", plan=retry_plan)
    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(failed))
        app.download_retry_plan_provider = planner
        app.download_retry_execution_provider = executor
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("a"); await pilot.pause(0.2)
            assert app.screen.id == "screen-downloads"
            assert calls == ["retry-job:0"]
    asyncio.run(scenario())


def test_confirm_download_once_shows_progress_then_removes_completed_track(tmp_path):
    started = Event()
    continue_to_processing = Event()
    processing = Event()
    finish = Event()
    completed = False
    calls = []
    queued = _job(1, "queue-record", (_item(tmp_path, "Queued Song", QueueStatus.PENDING),))
    done = _job(1, "queue-record", (_item(tmp_path, "Queued Song", QueueStatus.COMPLETED),))

    def provider():
        return _snapshot(done if completed else queued)

    def planner(settings, reference):
        return DownloadExecutionResult(
            DownloadExecutionStatus.READY,
            "Ready",
            plan=_execution_plan(tmp_path, reference),
        )

    def execute(settings, plan, *, progress):
        nonlocal completed
        calls.append(plan.reference)
        progress(DownloadProgress(plan.reference, DownloadExecutionStatus.DOWNLOADING, 25, 100, "Downloading…"))
        started.set()
        continue_to_processing.wait(timeout=5)
        progress(DownloadProgress(plan.reference, DownloadExecutionStatus.PROCESSING, 100, 100, "Processing lyrics and library metadata…"))
        processing.set()
        finish.wait(timeout=5)
        completed = True
        return DownloadExecutionResult(
            DownloadExecutionStatus.COMPLETED,
            "Queued Song finished downloading.",
            plan=plan,
        )

    async def scenario():
        app = _app(tmp_path, provider, plan=planner, execute=execute)
        async with app.run_test() as pilot:
            downloads = await _open_downloads(app, pilot)
            await pilot.press("a")
            await pilot.pause()
            await pilot.press("a", "a")
            await asyncio.to_thread(started.wait, 2)
            await pilot.pause()
            assert calls == ["queue-record:0"]
            now = _text(app, "#downloads-now")
            assert "Queued Song" in now and "25 B of 100 B" in now

            continue_to_processing.set()
            await asyncio.to_thread(processing.wait, 2)
            await pilot.pause()
            assert "Adding lyrics" in _text(app, "#downloads-now")

            runner = app.download_runner
            assert runner.running
            finish.set()
            await asyncio.to_thread(runner.wait)
            await pilot.pause()
            refresh = downloads._refresh_worker
            if refresh is not None:
                await refresh.wait()
                await pilot.pause()
            assert _text(app, "#downloads-list").startswith("Done\nQueued Song")
            assert not app.query_one("#downloads-now").display
            assert "finished downloading" in _text(app, "#downloads-status")
            assert app.get_screen("home").status is None
            assert app.get_screen("library").snapshot is None

    try:
        asyncio.run(scenario())
    finally:
        continue_to_processing.set()
        finish.set()


def test_download_failure_stays_visible_and_ineligible_states_do_not_start(tmp_path):
    failed_now = False
    plan_calls = []
    execution_calls = []
    queued = _job(1, "queued", (_item(tmp_path, "Queued Song", QueueStatus.PENDING),))
    failed = _job(
        1,
        "queued",
        (_item(
            tmp_path,
            "Queued Song",
            QueueStatus.FAILED,
            failure_stage=QueueFailureStage.VALIDATION,
            error="checksum mismatch",
        ),),
    )

    def provider():
        return _snapshot(failed if failed_now else queued)

    def planner(settings, reference):
        plan_calls.append(reference)
        return DownloadExecutionResult(
            DownloadExecutionStatus.READY,
            "Ready",
            plan=_execution_plan(tmp_path, reference),
        )

    def execute(settings, plan, *, progress):
        nonlocal failed_now
        execution_calls.append(plan.reference)
        failed_now = True
        return DownloadExecutionResult(
            DownloadExecutionStatus.FAILED,
            "File validation failed",
            plan=plan,
            failure_stage="File validation failed",
            error="checksum mismatch",
        )

    async def failure_scenario():
        app = _app(tmp_path, provider, plan=planner, execute=execute)
        async with app.run_test() as pilot:
            downloads = await _open_downloads(app, pilot)
            await pilot.press("a")
            await pilot.pause()
            await pilot.press("y")
            await pilot.pause()
            if downloads._refresh_worker is not None:
                await downloads._refresh_worker.wait()
                await pilot.pause()
            assert "Queued Song" in _text(app, "#downloads-list")
            assert "File validation failed: checksum mismatch" in _text(app, "#downloads-status")
            assert "Needs you" in _text(app, "#downloads-list")
            assert len(plan_calls) == 1
            assert execution_calls == ["queued:0"]

    async def active_scenario():
        active = _job(1, "active", (_item(tmp_path, "Moving", QueueStatus.DOWNLOADING),))
        app = _app(tmp_path, lambda: _snapshot(active), plan=planner, execute=execute)
        async with app.run_test() as pilot:
            await _open_downloads(app, pilot)
            await pilot.press("a", "x")
            assert "Moving" in _text(app, "#downloads-now") and not app.download_runner.running

    asyncio.run(failure_scenario())
    asyncio.run(active_scenario())


def test_confirmed_download_survives_screen_switch_and_reloads_authoritative_queue(tmp_path):
    started = Event()
    release = Event()
    completed = False
    queued = _job(1, "queue-record", (_item(tmp_path, "Queued Song", QueueStatus.PENDING),))
    done = _job(1, "queue-record", (_item(tmp_path, "Queued Song", QueueStatus.COMPLETED),))

    def provider():
        return _snapshot(done if completed else queued)

    def planner(settings, reference):
        return DownloadExecutionResult(
            DownloadExecutionStatus.READY,
            "Ready",
            plan=_execution_plan(tmp_path, reference),
        )

    def execute(settings, plan, *, progress):
        nonlocal completed
        started.set()
        release.wait(timeout=5)
        completed = True
        return DownloadExecutionResult(
            DownloadExecutionStatus.COMPLETED,
            "Queued Song finished downloading.",
            plan=plan,
        )

    async def scenario():
        app = _app(tmp_path, provider, plan=planner, execute=execute)
        async with app.run_test() as pilot:
            downloads = await _open_downloads(app, pilot)
            await pilot.press("a")
            await pilot.pause()
            await pilot.press("y")
            await asyncio.to_thread(started.wait, 2)
            runner = app.download_runner
            assert runner.running
            await pilot.press("2")
            assert app.screen.id == "screen-browse"
            release.set()
            await asyncio.to_thread(runner.wait)
            await pilot.pause()
            assert app.screen.id == "screen-browse"
            await pilot.press("4")
            await pilot.pause()
            refresh = downloads._refresh_worker
            if refresh is not None:
                await refresh.wait()
                await pilot.pause()
            assert _text(app, "#downloads-list").startswith("Done\nQueued Song")

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def _slow_batch(tmp_path):
    started, songs, seconds = Event(), [], []

    def execute(settings, plan, progress=None, should_stop=None):
        for number in range(200):
            if should_stop():
                break
            started.set()
            sleep(0.02)
            songs.append(number)
        return DownloadAllResult(DownloadBatchStatus.COMPLETED, "Stopped, the rest stay queued")

    job = _job(1, "job", (_item(tmp_path, "S0", QueueStatus.PENDING), _item(tmp_path, "S1", QueueStatus.PENDING)))
    app = _app(
        tmp_path,
        lambda: _snapshot(job),
        plan=lambda settings, reference: seconds.append(reference),
        batch_plan=lambda settings: DownloadAllPlan((_execution_plan(tmp_path, "job:0"),), 0, 0, 0, 0),
        batch_execute=execute,
    )
    return app, started, songs, seconds


async def _start_batch(app, pilot, started):
    screen = await _open_downloads(app, pilot)
    await pilot.press("d")
    await asyncio.to_thread(started.wait, 5)
    return screen


def test_d_pauses_the_queue_after_the_current_song(tmp_path):
    async def scenario():
        app, started, songs, seconds = _slow_batch(tmp_path)
        async with app.run_test() as pilot:
            screen = await _start_batch(app, pilot, started)
            runner = app.download_runner
            await pilot.pause()
            assert dict(screen.keys())["d"] == "Pause"
            await pilot.press("d")
            await asyncio.to_thread(runner.wait)
            assert len(songs) < 200 and seconds == []

    asyncio.run(scenario())


def test_quit_during_downloads_finishes_the_current_song_then_exits(tmp_path):
    async def scenario():
        app, started, songs, _ = _slow_batch(tmp_path)
        async with app.run_test() as pilot:
            await _start_batch(app, pilot, started)
            runner = app.download_runner
            await pilot.press("2")
            await pilot.press("q")
            await asyncio.to_thread(runner.wait)
            await pilot.pause()
            assert not app.is_running
            assert len(songs) < 200

    asyncio.run(scenario())


def test_download_all_shows_the_progress_of_each_song_in_the_list(tmp_path):
    halfway, go_on = [Event(), Event()], [Event(), Event()]
    done = []

    def queue():
        titles = ("First", "Second")
        statuses = [QueueStatus.COMPLETED if index in done else QueueStatus.PENDING for index in range(2)]
        return _snapshot(_job(1, "job", tuple(_item(tmp_path, *pair) for pair in zip(titles, statuses))))

    def execute(settings, plan, *, progress, should_stop):
        for index, title in enumerate(("First", "Second")):
            song = DownloadProgress(f"job:{index}", DownloadExecutionStatus.DOWNLOADING, 60, 100, "Downloading…")
            progress(DownloadBatchProgress(index + 1, 2, title, song))
            halfway[index].set()
            go_on[index].wait(5)
            done.append(index)
        return DownloadAllResult(DownloadBatchStatus.COMPLETED, "Download all finished", 2)

    plan = DownloadAllPlan((_execution_plan(tmp_path, "job:0"), _execution_plan(tmp_path, "job:1")), 0, 0, 0, 0)

    async def scenario():
        app = _app(tmp_path, queue, batch_plan=lambda settings: plan, batch_execute=execute)
        async with app.run_test(size=(120, 34)) as pilot:
            await _start_batch(app, pilot, halfway[0])
            await pilot.pause(0.1)
            assert "First" in _text(app, "#downloads-now") and "60 B of 100 B" in _text(app, "#downloads-now")
            assert "Second" not in _text(app, "#downloads-now")
            assert "Second" in _text(app, "#downloads-list") and "First" not in _text(app, "#downloads-list")
            go_on[0].set()
            await asyncio.to_thread(halfway[1].wait, 5)
            await _until(pilot, lambda: "Done\nFirst" in _text(app, "#downloads-list"))
            assert "Second" in _text(app, "#downloads-now")
            go_on[1].set()
            await _until(pilot, lambda: "Download all finished" in _text(app, "#downloads-status"))
            assert not app.query_one("#downloads-now").display

    try:
        asyncio.run(scenario())
    finally:
        for event in go_on:
            event.set()


def test_song_info_opens_at_once_and_fills_in_from_the_site(tmp_path):
    release = Event()
    done = replace(_item(tmp_path, "Finished", QueueStatus.COMPLETED), identifier="7")
    song = SongDetails(
        1, 7, "Finished", "unreleased", "DRFL", "3:21", ("Juice WRLD",), ("Producer",), "a.mp3",
        LyricAvailability.SYNCED, None, None, True, facts=(("Recorded", "March 28, 2018"),),
    )

    def details(settings, song_id):
        assert song_id == "7"
        release.wait(5)
        return song

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(_job(1, "done", (done,))))
        async with app.run_test(size=(120, 34)) as pilot:
            screen = await _open_downloads(app, pilot)
            screen._details_provider = details
            await pilot.press("enter", "i")
            await pilot.pause()
            assert "Your file" in _info(app) and "Recorded" not in _info(app)
            release.set()
            await _until(pilot, lambda: "March 28, 2018" in _info(app))
            assert "Producer" in _info(app)

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_songs_that_start_by_themselves_are_listed_apart_from_waiting_ones(tmp_path):
    started, release = Event(), Event()
    items = tuple(replace(_item(tmp_path, f"S{n}", QueueStatus.PENDING), identifier=str(n)) for n in range(3))
    plans = tuple(replace(_execution_plan(tmp_path, f"job:{n}", f"S{n}"), song_id=str(n)) for n in range(3))

    def execute(settings, plan, *, progress, should_stop):
        song = plan.eligible[0]
        progress(DownloadBatchProgress(1, 1, song.title, DownloadProgress(song.reference, DownloadExecutionStatus.DOWNLOADING)))
        started.set()
        release.wait(5)
        return DownloadAllResult(DownloadBatchStatus.COMPLETED, "Done", 1)

    async def scenario():
        app = _app(tmp_path, lambda: _snapshot(_job(1, "job", items)),
                   batch_plan=lambda settings: DownloadAllPlan(plans, 0, 0, 0, 0), batch_execute=execute)
        async with app.run_test(size=(120, 34)) as pilot:
            await _open_downloads(app, pilot)
            app.start_waiting([("job:0", "0")])
            await asyncio.to_thread(started.wait, 5)
            await _until(pilot, lambda: "S0" in _text(app, "#downloads-now"))
            await pilot.press("end", "a")
            await pilot.pause()
            rows = [row.strip() for row in _text(app, "#downloads-list").splitlines()]
            assert rows[0] == "Next" and rows[1].startswith("S2") and rows[3] == "Waiting" and rows[4].startswith("S1")
            release.set()
            await asyncio.to_thread(app.download_runner.wait, 5)

    try:
        asyncio.run(scenario())
    finally:
        release.set()
