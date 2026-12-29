from __future__ import annotations

import json
import os
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

try:  # Linux/macOS only; the app targets Linux, but stay importable elsewhere.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from ..backup.manager import ensure_data_dirs
from ..config.settings import DATA_DIR
from .models import AcquisitionFailureStage, AcquisitionItem, AcquisitionResult, AcquisitionState

DEFAULT_JOBS_FILE = DATA_DIR / "acquisition_jobs.json"


_THREAD_LOCKS: dict[Path, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: Path) -> threading.RLock:
    key = path.resolve() if path.is_absolute() else path.absolute()
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = _THREAD_LOCKS[key] = threading.RLock()
        return lock


class JobStoreError(RuntimeError):
    """Raised when the persistent acquisition job store is invalid or unusable."""


@dataclass(slots=True)
class JobItem:
    """Persistent state for one acquisition item inside a job."""

    item: AcquisitionItem
    state: AcquisitionState = AcquisitionState.PENDING
    bytes_written: int = 0
    resumed: bool = False
    error: str | None = None
    failure_stage: AcquisitionFailureStage | None = None
    retry_file_size: int | None = None
    retry_file_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "item": {
                "identifier": self.item.identifier,
                "title": self.item.title,
                "url": self.item.url,
                "destination": str(self.item.destination),
                "expected_size": self.item.expected_size,
                "expected_sha256": self.item.expected_sha256,
                "metadata": dict(self.item.metadata),
            },
            "state": self.state.value,
            "bytes_written": self.bytes_written,
            "resumed": self.resumed,
            "error": self.error,
            "failure_stage": self.failure_stage.value if self.failure_stage else None,
            "retry_file_size": self.retry_file_size,
            "retry_file_sha256": self.retry_file_sha256,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "JobItem":
        try:
            item_raw = raw["item"]
            item = AcquisitionItem(
                identifier=str(item_raw["identifier"]),
                title=str(item_raw["title"]),
                url=str(item_raw["url"]),
                destination=Path(str(item_raw["destination"])),
                expected_size=item_raw.get("expected_size"),
                expected_sha256=item_raw.get("expected_sha256"),
                metadata={str(k): str(v) for k, v in dict(item_raw.get("metadata", {})).items()},
            )
            state = AcquisitionState(str(raw.get("state", AcquisitionState.PENDING.value)))
            failure_stage_raw = raw.get("failure_stage")
            failure_stage = (
                AcquisitionFailureStage(str(failure_stage_raw))
                if failure_stage_raw not in (None, "")
                else None
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise JobStoreError(f"Invalid acquisition job item: {exc}") from exc

        return cls(
            item=item,
            state=state,
            bytes_written=int(raw.get("bytes_written", 0)),
            resumed=bool(raw.get("resumed", False)),
            error=raw.get("error"),
            failure_stage=failure_stage,
            retry_file_size=(
                int(raw["retry_file_size"])
                if raw.get("retry_file_size") is not None
                else None
            ),
            retry_file_sha256=(
                str(raw["retry_file_sha256"])
                if raw.get("retry_file_sha256")
                else None
            ),
        )


@dataclass(slots=True)
class AcquisitionJob:
    """A persistent batch of explicitly selected acquisition items."""

    job_id: str
    created_at: str
    updated_at: str
    items: list[JobItem] = field(default_factory=list)

    @property
    def state(self) -> AcquisitionState:
        states = [entry.state for entry in self.items]
        if not states:
            return AcquisitionState.COMPLETE
        if any(state is AcquisitionState.FAILED for state in states):
            return AcquisitionState.FAILED
        if all(state in {AcquisitionState.COMPLETE, AcquisitionState.SKIPPED} for state in states):
            return AcquisitionState.COMPLETE
        if any(state in {AcquisitionState.DOWNLOADING, AcquisitionState.VALIDATING} for state in states):
            return AcquisitionState.DOWNLOADING
        return AcquisitionState.PENDING

    @classmethod
    def new(cls, items: Iterable[AcquisitionItem], *, job_id: str | None = None) -> "AcquisitionJob":
        now = datetime.now(timezone.utc).isoformat()
        return cls(
            job_id=job_id or uuid.uuid4().hex,
            created_at=now,
            updated_at=now,
            items=[JobItem(item=item) for item in items],
        )

    def touch(self) -> None:
        self.updated_at = datetime.now(timezone.utc).isoformat()

    def get(self, index: int) -> JobItem:
        try:
            return self.items[index]
        except IndexError as exc:
            raise JobStoreError(f"Acquisition job item index out of range: {index}") from exc

    def record_result(self, index: int, result: AcquisitionResult) -> None:
        entry = self.get(index)
        entry.state = result.state
        entry.bytes_written = result.bytes_written
        entry.resumed = result.resumed
        entry.error = result.error
        entry.failure_stage = result.failure_stage
        entry.retry_file_size = None
        entry.retry_file_sha256 = None
        self.touch()

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "state": self.state.value,
            "items": [entry.to_dict() for entry in self.items],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AcquisitionJob":
        try:
            return cls(
                job_id=str(raw["job_id"]),
                created_at=str(raw["created_at"]),
                updated_at=str(raw["updated_at"]),
                items=[JobItem.from_dict(item) for item in raw.get("items", [])],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise JobStoreError(f"Invalid acquisition job: {exc}") from exc


class JobStore:
    """Small JSON-backed store for resumable acquisition jobs.

    The store writes atomically and keeps individual jobs keyed by ID, so a
    process restart cannot leave the entire state file half-written.
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_JOBS_FILE

    def _ensure_parent(self) -> None:
        if self.path == DEFAULT_JOBS_FILE:
            ensure_data_dirs()
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load_raw(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"jobs": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise JobStoreError(f"Could not read acquisition job store: {self.path}") from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("jobs", {}), dict):
            raise JobStoreError(f"Invalid acquisition job store format: {self.path}")
        return raw

    def _save_raw(self, raw: dict[str, Any]) -> None:
        self._ensure_parent()
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            raise JobStoreError(f"Could not write acquisition job store: {self.path}") from exc

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Serialize read-modify-write cycles across threads and processes.

        The TUI runs downloads, queue additions and queue edits on separate
        worker threads, and the CLI may run at the same time. Without a lock a
        progress save from a running download can overwrite a job that was
        added or edited a moment earlier.
        """

        with _thread_lock(self.path):
            if fcntl is None:
                yield
                return
            self._ensure_parent()
            lock_path = self.path.with_name(self.path.name + ".lock")
            with lock_path.open("a") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def save(self, job: AcquisitionJob) -> None:
        with self._locked():
            raw = self._load_raw()
            job.touch()
            raw["jobs"][job.job_id] = job.to_dict()
            self._save_raw(raw)

    def save_entry(self, job: AcquisitionJob, index: int) -> bool:
        """Persist one item of ``job`` without overwriting the rest of the job.

        A running download holds its own copy of the job. Saving the whole
        copy would undo queue edits made meanwhile (a removed song coming
        back, or another item's progress being reverted). This merges only the
        given item into the stored job, matched by identifier and destination.
        Returns False when the item was removed from the queue meanwhile.
        """

        entry = job.get(index)
        with self._locked():
            raw = self._load_raw()
            payload = raw["jobs"].get(job.job_id)
            if payload is None:
                return False
            stored = AcquisitionJob.from_dict(payload)
            target: int | None = None
            candidates = [index] + [i for i in range(len(stored.items)) if i != index]
            for position in candidates:
                if position >= len(stored.items):
                    continue
                other = stored.items[position].item
                if other.identifier == entry.item.identifier and other.destination == entry.item.destination:
                    target = position
                    break
            if target is None:
                return False
            stored.items[target] = entry
            job.touch()
            stored.updated_at = job.updated_at
            raw["jobs"][job.job_id] = stored.to_dict()
            self._save_raw(raw)
            return True

    def create(self, items: Iterable[AcquisitionItem], *, job_id: str | None = None) -> AcquisitionJob:
        job = AcquisitionJob.new(items, job_id=job_id)
        self.save(job)
        return job

    def get(self, job_id: str) -> AcquisitionJob | None:
        raw = self._load_raw()
        payload = raw["jobs"].get(job_id)
        return AcquisitionJob.from_dict(payload) if payload is not None else None

    def list(self) -> list[AcquisitionJob]:
        raw = self._load_raw()
        jobs = [AcquisitionJob.from_dict(payload) for payload in raw["jobs"].values()]
        return sorted(jobs, key=lambda job: job.created_at, reverse=True)

    def delete(self, job_id: str) -> bool:
        with self._locked():
            raw = self._load_raw()
            if job_id not in raw["jobs"]:
                return False
            del raw["jobs"][job_id]
            self._save_raw(raw)
            return True

    @property
    def _running_path(self) -> Path:
        return self.path.with_name(self.path.name + ".running")

    @contextmanager
    def running(self) -> Iterator[None]:
        """Show other 999 processes that a job is being run right now.

        The system drops the lock when the process ends, even if it is killed,
        so a leftover lock file never looks like a running download.
        """

        if fcntl is None:
            yield
            return
        self._ensure_parent()
        with self._running_path.open("a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            yield

    def recover_interrupted(self) -> list[AcquisitionJob]:
        """Reset in-progress items left by a killed run so they can start again.

        Does nothing while any 999 process is running a job, because its items
        are in progress for real.
        """

        if fcntl is None or not self.path.exists():
            return []
        with self._running_path.open("a") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return []
            return self._reset_transient()

    def _reset_transient(self) -> list[AcquisitionJob]:
        changed: list[AcquisitionJob] = []
        transient = {
            AcquisitionState.CHECKING_EXISTING,
            AcquisitionState.DOWNLOADING,
            AcquisitionState.VALIDATING,
        }
        with self._locked():
            raw = self._load_raw()
            for job_id, payload in raw.get("jobs", {}).items():
                job = AcquisitionJob.from_dict(payload)
                interrupted = [entry for entry in job.items if entry.state in transient]
                if not interrupted:
                    continue
                for entry in interrupted:
                    entry.state = AcquisitionState.PENDING
                    entry.error = "Recovered after an interrupted acquisition run"
                    entry.resumed = False
                job.touch()
                raw["jobs"][job_id] = job.to_dict()
                changed.append(job)
            if changed:
                self._save_raw(raw)
        return changed
