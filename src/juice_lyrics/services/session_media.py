"""Session edits and studio session files hosted next to the main catalogue.

juicewrldapi.com does not link these files from song records: recording-session
songs come back with an empty ``path`` and only text fields such as
``session_titles``. The files live in the hosted file tree instead::

    Session Edits/<N. Era (Sessions)>/<Song> [Session Edit].mp3
    Studio Sessions/<N. Era (Sessions)>/<Song> (ProTools).zip

This module indexes those two folders with ``GET /files/list-all/`` and pairs
files with catalogue songs by title, version and era. Matching is deliberately
conservative: when a title is ambiguous the song simply shows no session media.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..acquisition.duplicates import find_duplicate
from ..acquisition.jobs import DEFAULT_JOBS_FILE, JobStoreError
from ..acquisition.models import AcquisitionItem
from ..api.client import build_download_url, get_eras, list_all_files
from ..config.settings import Settings
from .acquisition_queue import QueueStatus
from .catalogue import CatalogueSearchResult
from .download_queue import (
    PlannedQueueItem,
    QueueBatchAddItem,
    QueueBatchAddItemStatus,
    QueueBatchAddPlan,
    QueueBatchAddResult,
    QueueBatchAddStatus,
    get_queue_snapshot,
)


class SessionAssetKind(str, Enum):
    EDIT = "session_edit"
    FILES = "session_files"

    @property
    def root(self) -> str:
        return "Session Edits" if self is SessionAssetKind.EDIT else "Studio Sessions"

    @property
    def label(self) -> str:
        return "Session edit" if self is SessionAssetKind.EDIT else "Session files"

    @property
    def extensions(self) -> frozenset[str]:
        return frozenset({".mp3"}) if self is SessionAssetKind.EDIT else frozenset({".zip"})


@dataclass(frozen=True, slots=True)
class SessionAsset:
    kind: SessionAssetKind
    name: str
    path: str
    size: int | None
    folder: str | None

    @property
    def stem(self) -> str:
        return PurePosixPath(self.name).stem

    @property
    def size_label(self) -> str:
        return format_size(self.size)


@dataclass(frozen=True, slots=True)
class SessionIndex:
    assets: tuple[SessionAsset, ...]

    def of_kind(self, kind: SessionAssetKind) -> tuple[SessionAsset, ...]:
        return tuple(asset for asset in self.assets if asset.kind is kind)


@dataclass(frozen=True, slots=True)
class SongSessionMedia:
    edits: tuple[SessionAsset, ...] = ()
    files: tuple[SessionAsset, ...] = ()

    def of_kind(self, kind: SessionAssetKind) -> tuple[SessionAsset, ...]:
        return self.edits if kind is SessionAssetKind.EDIT else self.files

    @property
    def empty(self) -> bool:
        return not self.edits and not self.files


Lister = Callable[..., list[dict[str, Any]]]
EraLoader = Callable[..., list[dict[str, Any]]]


def format_size(size: int | None) -> str:
    if size is None:
        return "unknown size"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}")
_VERSION = re.compile(r"[\(\[\{]\s*v(\d+)\s*[\)\]\}]", re.I)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    return text.lower()


def title_key(text: str) -> str:
    """Normalized core title: bracketed parts (features, versions, tags) removed."""

    # Hosted filenames sometimes use "_" where an apostrophe was ("Don_t Care").
    text = _BRACKETS.sub(" ", _fold(text).replace("’", "'"))
    text = text.replace("'", "").replace("_", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def title_version(text: str) -> int | None:
    match = _VERSION.search(str(text))
    return int(match.group(1)) if match else None


def _folder_key(folder: str | None) -> str | None:
    if not folder:
        return None
    text = re.sub(r"^\s*\d+\.\s*", "", folder)
    text = re.sub(r"\(sessions\)", " ", text, flags=re.I)
    key = re.sub(r"[^a-z0-9]+", "", _fold(text))
    if key in {"", "other", "videos"}:
        return None
    return key


def _era_key(text: str | None) -> str | None:
    if not text:
        return None
    return re.sub(r"[^a-z0-9]+", "", _fold(text)) or None


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def parse_listing(kind: SessionAssetKind, items: Iterable[Mapping[str, Any]]) -> tuple[SessionAsset, ...]:
    assets: list[SessionAsset] = []
    for item in items:
        if not isinstance(item, Mapping) or item.get("type") != "file":
            continue
        path = str(item.get("path") or item.get("fullPath") or "").strip().strip("/")
        if not path:
            continue
        parts = PurePosixPath(path).parts
        if len(parts) < 2 or parts[0] != kind.root or ".." in parts:
            continue
        name = str(item.get("name") or parts[-1]).strip()
        if PurePosixPath(name).suffix.lower() not in kind.extensions:
            continue
        folder = parts[1] if len(parts) > 2 else None
        assets.append(SessionAsset(kind, name, path, _int_or_none(item.get("size")), folder))
    return tuple(assets)


def load_session_index(
    settings: Settings,
    *,
    refresh: bool = False,
    lister: Lister = list_all_files,
) -> SessionIndex:
    assets: list[SessionAsset] = []
    for kind in SessionAssetKind:
        assets.extend(parse_listing(kind, lister(settings, kind.root, refresh=refresh)))
    return SessionIndex(tuple(assets))


def era_descriptions(settings: Settings, *, refresh: bool = False, loader: EraLoader = get_eras) -> dict[str, str]:
    """Map short era names (``DRFL``) to their descriptions (``Death Race For Love``)."""

    mapping: dict[str, str] = {}
    try:
        eras = loader(settings, refresh=refresh)
    except Exception:
        return mapping
    for era in eras:
        name = str(era.get("name") or "").strip()
        description = str(era.get("description") or "").strip()
        if name and description:
            mapping[name] = description
    return mapping


def _asset_keys(asset: SessionAsset) -> set[str]:
    """Title keys for a file; combined sessions ("A + B (ProTools).zip") count for both songs."""

    stem = asset.stem
    keys = {title_key(stem)}
    if " + " in stem:
        keys.update(title_key(part) for part in stem.split(" + "))
    keys.discard("")
    return keys


def _match_titles(index_assets: Sequence[SessionAsset], titles: Sequence[str], version: int | None) -> list[SessionAsset]:
    keys = {key for title in titles if (key := title_key(title))}
    if not keys:
        return []
    return [
        asset for asset in index_assets
        if _asset_keys(asset) & keys and title_version(asset.stem) == version
    ]


def _same_era(song_key: str, folder_key: str) -> bool:
    if song_key == folder_key:
        return True
    shorter, longer = sorted((song_key, folder_key), key=len)
    return len(shorter) >= 6 and longer.startswith(shorter)  # "affliction" / "afflictions"


def match_song(
    index: SessionIndex,
    *,
    title: str | None,
    alternate_titles: Sequence[str] = (),
    era: str | None = None,
) -> SongSessionMedia:
    """Find the session edits and session files that belong to one song.

    The primary title is tried first; alternate titles are only used when it
    finds nothing. When the song's era is known, only files in that era's
    folder (or in folders with no era, such as "12. Other") are considered,
    so same-named songs from different eras do not get mixed up. A song whose
    era has no hosted folder therefore shows nothing rather than a guess.
    """

    if not title:
        return SongSessionMedia()
    version = title_version(title)
    era_key = _era_key(era)

    def pick(kind: SessionAssetKind) -> tuple[SessionAsset, ...]:
        candidates = index.of_kind(kind)
        if era_key is not None:
            candidates = tuple(
                asset for asset in candidates
                if (folder := _folder_key(asset.folder)) is None or _same_era(era_key, folder)
            )
        found = _match_titles(candidates, [title], version)
        if not found and alternate_titles:
            found = _match_titles(candidates, list(alternate_titles), version)
        return tuple(sorted(found, key=lambda asset: asset.path.casefold()))

    return SongSessionMedia(edits=pick(SessionAssetKind.EDIT), files=pick(SessionAssetKind.FILES))


def session_media_for_result(
    settings: Settings,
    result: CatalogueSearchResult,
    *,
    alternate_titles: Sequence[str] = (),
    refresh: bool = False,
    index_loader: Callable[..., SessionIndex] | None = None,
    era_loader: Callable[..., dict[str, str]] | None = None,
) -> SongSessionMedia:
    index = (index_loader or load_session_index)(settings, refresh=refresh)
    eras = (era_loader or era_descriptions)(settings, refresh=refresh)
    era = eras.get(result.era or "", result.era)
    return match_song(index, title=result.title, alternate_titles=alternate_titles, era=era)


def _safe_component(value: str) -> str:
    value = re.sub(r"[\x00-\x1f\x7f/\\]", "", value).strip(" .")
    if not value or value in {".", ".."}:
        raise ValueError("unsafe path component")
    return value


def asset_destination(asset: SessionAsset, music_dir: Path) -> Path:
    """Save session media where ordinary downloads go: ``<music>/<file>``.

    Hosted names already say what they are (``Song [Session Edit].mp3``,
    ``Song (ProTools).zip``), so they never collide with the main recording.
    """

    return Path(music_dir) / _safe_component(asset.name)


def legacy_asset_destination(asset: SessionAsset, music_dir: Path) -> Path:
    """Where 999 saved session media before it used the normal download folder."""

    parts = [_safe_component(asset.kind.root)]
    if asset.folder:
        parts.append(_safe_component(asset.folder))
    parts.append(_safe_component(asset.name))
    return Path(music_dir).joinpath(*parts)


def asset_item(asset: SessionAsset, *, song_id: str, music_dir: Path, api_base: str, era: str | None = None) -> AcquisitionItem:
    metadata = {"kind": asset.kind.value, "source_path": asset.path}
    if era:
        metadata["era"] = era
    return AcquisitionItem(
        identifier=f"{song_id}:{asset.kind.value}:{asset.stem}",
        title=asset.stem,
        url=build_download_url(api_base, asset.path),
        destination=asset_destination(asset, music_dir),
        expected_size=asset.size,
        metadata=metadata,
    )


def plan_session_queue_additions(
    settings: Settings,
    selections: Sequence[CatalogueSearchResult],
    kind: SessionAssetKind,
    *,
    destination_dir: Path | None = None,
    jobs_path: Path = DEFAULT_JOBS_FILE,
    media_lookup: Callable[[Settings, CatalogueSearchResult], SongSessionMedia] | None = None,
    queue_reader: Callable[[Path], Any] = get_queue_snapshot,
    duplicate_finder: Callable[..., Any] = find_duplicate,
) -> QueueBatchAddResult:
    """Plan queue additions for the session edits or session files of selected songs.

    The returned plan is persisted with ``add_batch_to_download_queue`` exactly
    like ordinary songs, so session downloads share the queue, resume and retry
    behaviour. Session edits (MP3) also get lyrics and an ``.lrc`` sidecar.
    """

    if not selections:
        return QueueBatchAddResult(QueueBatchAddStatus.NOTHING_TO_ADD, "Select one or more songs first.")
    lookup = media_lookup or (lambda s, result: session_media_for_result(s, result))
    target_dir = Path(destination_dir or settings.music_dir).expanduser()
    try:
        snapshot = queue_reader(Path(jobs_path))
    except PermissionError:
        return QueueBatchAddResult(QueueBatchAddStatus.SAVE_FAILED, "Unable to inspect the queue: permission denied.")
    except (JobStoreError, OSError) as exc:
        return QueueBatchAddResult(QueueBatchAddStatus.SAVE_FAILED, f"Unable to inspect the queue: {exc}")

    queued_destinations = {
        queued.destination
        for job in snapshot.jobs
        for queued in job.items
        if queued.status not in {QueueStatus.COMPLETED, QueueStatus.SKIPPED}
    }
    outcomes: list[QueueBatchAddItem] = []
    seen: set[Path] = set()
    for selection in selections:
        song_id = str(selection.song_id) if selection.song_id is not None else None
        title = selection.title or "Unknown song"
        if song_id is None or not selection.title:
            outcomes.append(QueueBatchAddItem(song_id, title, QueueBatchAddItemStatus.STALE, "Stable catalogue metadata is unavailable."))
            continue
        try:
            media = lookup(settings, selection)
        except Exception as exc:
            outcomes.append(QueueBatchAddItem(song_id, title, QueueBatchAddItemStatus.INVALID, f"Unable to load session media: {exc}"))
            continue
        assets = media.of_kind(kind)
        if not assets:
            outcomes.append(QueueBatchAddItem(song_id, title, QueueBatchAddItemStatus.UNAVAILABLE, f"No {kind.label.lower()} on the site."))
            continue
        for asset in assets:
            try:
                item = asset_item(asset, song_id=song_id, music_dir=target_dir, api_base=settings.api_base, era=selection.era)
            except ValueError as exc:
                outcomes.append(QueueBatchAddItem(song_id, asset.stem, QueueBatchAddItemStatus.INVALID, f"Unsafe file name: {exc}"))
                continue
            if item.destination in seen or item.destination in queued_destinations:
                outcomes.append(QueueBatchAddItem(song_id, asset.stem, QueueBatchAddItemStatus.ALREADY_QUEUED, "Already in Downloads."))
                continue
            seen.add(item.destination)
            legacy = legacy_asset_destination(asset, target_dir)
            if legacy.is_file():
                outcomes.append(QueueBatchAddItem(song_id, asset.stem, QueueBatchAddItemStatus.ALREADY_DOWNLOADED, f"Already downloaded at {legacy}."))
                continue
            duplicate = duplicate_finder(item, search_dir=item.destination.parent)
            if duplicate is not None:
                outcomes.append(QueueBatchAddItem(song_id, asset.stem, QueueBatchAddItemStatus.ALREADY_DOWNLOADED, f"Already downloaded at {duplicate.path}."))
                continue
            planned = PlannedQueueItem(
                item=item,
                song_id=song_id,
                artist=", ".join(selection.artists) or None,
                category=selection.category,
                era=selection.era,
            )
            outcomes.append(QueueBatchAddItem(song_id, asset.stem, QueueBatchAddItemStatus.ELIGIBLE, f"Ready to add ({asset.size_label}).", planned))

    plan = QueueBatchAddPlan(tuple(outcomes))
    if plan.eligible:
        total = sum(entry.planned.item.expected_size or 0 for entry in outcomes if entry.planned is not None)
        noun = kind.label.lower()
        return QueueBatchAddResult(QueueBatchAddStatus.READY, f"Ready to add {len(plan.eligible)} {noun} file(s), {format_size(total)}.", plan=plan)
    reasons = sorted({entry.message for entry in outcomes}) or ["Nothing to add."]
    return QueueBatchAddResult(QueueBatchAddStatus.NOTHING_TO_ADD, " · ".join(reasons), plan=plan)
