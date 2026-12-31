from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config.settings import BACKUP_DIR, DATA_DIR
from ..lyrics.sidecar import sidecar_lrc_path
from .lyrics import LYRICS_SUFFIX, replace_file, restore_lyrics, saved_lyrics

# Backups only hold lyrics, so many of them fit in very little space.
BACKUP_RETENTION_COUNT = 30
# Older versions kept copies of songs that were only just downloaded.
DOWNLOAD_BACKUP_PURPOSE = "acquisition lyric post-processing"
BACKUP_AUDIO_SUFFIXES = frozenset({".mp3", ".flac", ".m4a"})

logger = logging.getLogger(__name__)


def _backup_audio_files(root: Path) -> tuple[Path, ...]:
    return tuple(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.casefold() in BACKUP_AUDIO_SUFFIXES
    )


def _backup_lrc_files(root: Path) -> tuple[Path, ...]:
    return tuple(
        path for path in root.rglob("*") if path.is_file() and path.suffix.casefold() == ".lrc"
    )


@dataclass(frozen=True, slots=True)
class BackupRecord:
    """A completed backup with an authoritative manifest timestamp."""

    path: Path
    created_at: datetime
    from_download: bool = False

    @property
    def file_count(self) -> int:
        """Number of songs that this backup can put back."""

        try:
            return len(_backup_audio_files(self.path)) + len(saved_lyrics(self.path))
        except OSError:
            return 0

    @property
    def full_copies(self) -> bool:
        """Whether whole songs are in it, instead of only their lyrics."""

        return bool(_backup_audio_files(self.path))

    @property
    def size(self) -> int:
        try:
            return sum(path.stat().st_size for path in self.path.rglob("*") if path.is_file())
        except OSError:
            return 0

    @property
    def lrc_count(self) -> int:
        """Number of ``.lrc`` lyric files saved next to that audio."""

        try:
            return len(_backup_lrc_files(self.path))
        except OSError:
            return 0


@dataclass(frozen=True, slots=True)
class BackupPruneResult:
    """Conservative result of applying rolling backup retention."""

    removed: tuple[Path, ...] = ()
    error: str | None = None


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_backup_root() -> Path:
    ensure_data_dirs()
    stem = datetime.now().strftime("%Y%m%d-%H%M%S")
    for counter in range(10_000):
        suffix = "" if counter == 0 else f"-{counter:02d}"
        root = BACKUP_DIR / f"{stem}{suffix}"
        try:
            root.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        return root
    raise RuntimeError("Could not allocate a unique backup directory.")


def backup_file(path: Path, root: Path, base: Path) -> Path:
    destination = root / path.relative_to(base)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)
    return destination


def restore_file(backup: Path, destination: Path) -> None:
    replace_file(backup, destination)


def _read_backup(root: Path) -> BackupRecord | None:
    """Read a completed backup's manifest without trusting its filename."""

    if not root.is_dir() or root.is_symlink():
        return None
    try:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        raw_created = manifest.get("created") if isinstance(manifest, dict) else None
        if not isinstance(raw_created, str):
            return None
        files = manifest.get("files")
        if not (isinstance(files, list) and files) and not _backup_audio_files(root) and not saved_lyrics(root):
            return None
        created_at = datetime.fromisoformat(raw_created.replace("Z", "+00:00"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    from_download = isinstance(files, list) and bool(files) and all(
        isinstance(entry, dict) and entry.get("purpose") == DOWNLOAD_BACKUP_PURPOSE
        for entry in files
    )
    return BackupRecord(root, created_at.astimezone(timezone.utc), from_download)


def list_backups(backup_dir: Path = BACKUP_DIR) -> tuple[BackupRecord, ...]:
    """List completed backups oldest-first without modifying the directory."""

    directory = Path(backup_dir)
    if not directory.is_dir():
        return ()
    try:
        children = tuple(directory.iterdir())
    except OSError:
        return ()
    records: list[BackupRecord] = []
    for child in children:
        record = _read_backup(child)
        if record is not None:
            records.append(record)
    return tuple(sorted(records, key=lambda record: (record.created_at, record.path.name)))


def prune_backup_history(
    backup_dir: Path = BACKUP_DIR,
    *,
    keep: int = BACKUP_RETENTION_COUNT,
    protected: Path | None = None,
    remover: Callable[[Path], None] = shutil.rmtree,
) -> BackupPruneResult:
    """Keep the newest backups of lyrics. Stops on the first prune failure.

    Backups with full copies of songs, which older versions made, are never removed
    here. The user decides about those in Library.
    """

    if keep < 0:
        raise ValueError("keep must not be negative")
    records = [record for record in list_backups(Path(backup_dir)) if not record.full_copies]
    newest = {record.path for record in (records[-keep:] if keep else ())}
    if protected is not None:
        newest.add(Path(protected))
    removed: list[Path] = []
    for record in records:
        if record.path in newest:
            continue
        try:
            remover(record.path)
        except Exception as exc:
            return BackupPruneResult(tuple(removed), f"could not remove old backup {record.path}: {exc}")
        removed.append(record.path)
    return BackupPruneResult(tuple(removed))


def delete_backup(record: BackupRecord) -> None:
    """Delete one backup because the user asked for it."""

    if _read_backup(record.path) is None:
        raise RuntimeError("This backup is no longer there.")
    shutil.rmtree(record.path)


def write_manifest(root: Path, entries: list[dict[str, Any]]) -> None:
    """Finalize a backup, then apply retention without invalidating that backup."""

    (root / "manifest.json").write_text(
        json.dumps(
            {"created": now_iso(), "files": entries},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # Some batch failures occur after the pristine audio was copied but before
    # its manifest entry was assembled.  That copy is still a recoverable
    # backup.  Conversely, an empty root after every copy failed must not
    # trigger deletion of older backups.
    try:
        has_backup_file = bool(entries) or bool(_backup_audio_files(root)) or bool(saved_lyrics(root))
    except OSError as exc:
        logger.warning("Backup created, but retention cleanup could not inspect it: %s", exc)
        return
    if not has_backup_file:
        return
    result = prune_backup_history(root.parent, protected=root)
    if result.error:
        logger.warning("Backup created, but retention cleanup failed: %s", result.error)


def restore_backup(root: Path, base: Path) -> int:
    """Put back what a backup holds; return the number of songs.

    Full copies replace the whole file. Saved lyrics only replace the lyrics, and
    songs that were moved, or whose sound changed since, are left alone.
    """

    restored = 0
    for source in _backup_audio_files(root):
        restore_file(source, base / source.relative_to(root))
        restored += 1
    lyrics = saved_lyrics(root)
    kept = {sidecar_lrc_path(path.with_name(path.name.removesuffix(LYRICS_SUFFIX))) for path in lyrics}
    for source in _backup_lrc_files(root):
        if source not in kept:
            restore_file(source, base / source.relative_to(root))
    if not lyrics:
        return restored
    undo = make_backup_root()
    done: list[dict[str, Any]] = []
    try:
        for saved in lyrics:
            if restore_lyrics(saved, root, base, undo):
                done.append({"file": str(saved.relative_to(root)), "purpose": "before going back to a backup"})
    finally:
        if done:
            write_manifest(undo, done)
        else:
            shutil.rmtree(undo, ignore_errors=True)
    return restored + len(done)
