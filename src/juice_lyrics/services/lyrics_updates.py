"""Find and apply lyric corrections published by the catalogue.

The site regularly fixes inaccurate ``lyrics`` and ``synced_lyrics``. This
service compares what 999 would write today (embedded lyrics and the adjacent
``.lrc``) with what is already on disk for every track that has a confirmed
catalogue identity, then applies only the corrections the user selects.

Checking is read-only. Applying reuses the established safety pipeline:
backup before any media mutation, verification with automatic restore,
atomic LRC writes, and a state.json update so later Sync runs and manual
identity locks still recognise the rewritten file.
"""

from __future__ import annotations

import difflib
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from mutagen.flac import FLAC
from mutagen.id3 import ID3, ID3NoHeaderError
from mutagen.mp4 import MP4

from ..api.client import get_song, search_songs
from ..backup.lyrics import discard_copy, save_lyrics
from ..backup.manager import backup_file, make_backup_root, now_iso, restore_file, write_manifest
from ..config.settings import STATE_FILE, Settings
from ..library.media import is_flac, is_m4a
from ..lyrics.engine import DESCRIPTION, embed_lyrics, parse_synced_lyrics, verify_file, write_lrc
from ..lyrics.sidecar import sidecar_lrc_path
from ..lyrics.word_timing import (
    WORD_MODE_LINE,
    is_word_timed,
    normalize_word_mode,
    site_synced_lines,
    strip_word_stamps,
)
from ..rmpc.integration import notify_rmpc_index
from ..state import (
    file_fingerprint,
    read_state_file,
    resolve_state_entry,
    sha256_file,
    write_state_file,
)
from .catalogue_identity import CatalogueIndex, identify_session_edit, load_catalogue_records
from .library_status import LibrarySnapshot, LibraryTrack, get_library_snapshot
from .song_memory import LYRICS_FIELD, lyrics_hash, own_lyrics
from .manual_identity import IDENTITY_LOCK_FIELD, IDENTITY_SOURCE_FIELD

# Fetching one song costs one request; one catalogue page holds up to
# ``CATALOGUE_PAGE_SIZE`` songs. Up to this many identified songs, per-song
# requests are cheaper than walking the catalogue.
PER_SONG_LIMIT = 40
CATALOGUE_PAGE_SIZE = 100
MAX_CATALOGUE_PAGES = 200


class LyricsUpdateKind(str, Enum):
    CHANGED = "changed"  # lyric text differs
    TIMING = "timing"  # same words, corrected timestamps
    ADDED = "added"  # the site now has lyrics this file does not
    SYNCED = "synced"  # the site replaced plain lyrics with synced (timed) lyrics
    # The site has word-for-word timing and the file already has the same
    # lyrics line by line. Offered, never preselected: many players can't show it.
    WORD_TIMED = "word_timed"
    CURRENT = "current"
    NO_SITE_LYRICS = "no_site_lyrics"  # nothing to apply; local lyrics kept
    NOT_IN_CATALOGUE = "not_in_catalogue"
    FAILED = "failed"

    @property
    def actionable(self) -> bool:
        return self in {
            LyricsUpdateKind.CHANGED,
            LyricsUpdateKind.TIMING,
            LyricsUpdateKind.ADDED,
            LyricsUpdateKind.SYNCED,
            LyricsUpdateKind.WORD_TIMED,
        }

    @property
    def preselected(self) -> bool:
        """Selected by default; word-for-word lyrics need an explicit pick."""

        return self.actionable and self is not LyricsUpdateKind.WORD_TIMED


SyncedLines = tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class LyricsUpdate:
    """Comparison result for one local file."""

    path: Path
    reference: str
    title: str
    song_id: str
    kind: LyricsUpdateKind
    embedded_changed: bool = False
    lrc_changed: bool = False
    diff: tuple[str, ...] = ()
    lines_added: int = 0
    lines_removed: int = 0
    timing_changes: int = 0
    synced: SyncedLines = ()
    plain: str = ""
    record: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    content_fingerprint: tuple[int, ...] | None = None
    sidecar_fingerprint: tuple[int, ...] | None = None
    error: str | None = None
    # How the song was recognised when the Library had no stored identity
    # (for example after its tags were edited); None when it already had one.
    identity_method: str | None = None
    # The .lrc on disk has word-for-word timing that this update replaces.
    replaces_word_timing: bool = False
    # The lyrics on disk look like the user's own: "edited" or "length", see
    # ``song_memory.own_lyrics``. Such a song is only updated when picked itself.
    own_version: str | None = None

    @property
    def actionable(self) -> bool:
        return self.kind.actionable

    @property
    def preselected(self) -> bool:
        return self.kind.preselected and self.own_version is None

    @property
    def summary(self) -> str:
        parts: list[str] = []
        if self.kind is LyricsUpdateKind.ADDED:
            parts.append("lyrics now available")
        elif self.kind is LyricsUpdateKind.SYNCED:
            parts.append("synced lyrics now available")
        elif self.kind is LyricsUpdateKind.WORD_TIMED:
            parts.append("word-for-word timing available")
        if self.replaces_word_timing:
            parts.append("replaces word-for-word with line timing")
        if self.lines_added or self.lines_removed:
            parts.append(f"+{self.lines_added}/-{self.lines_removed} lines")
        if self.timing_changes:
            parts.append(f"{self.timing_changes} timing fix{'es' if self.timing_changes != 1 else ''}")
        targets = [name for name, changed in (("embedded", self.embedded_changed), (".lrc", self.lrc_changed)) if changed]
        if targets:
            parts.append(" + ".join(targets))
        return " · ".join(parts) or self.kind.value


@dataclass(frozen=True, slots=True)
class SkippedTrack:
    """A library file the check could not tie to exactly one catalogue song."""

    path: Path
    reference: str
    reason: str


@dataclass(frozen=True, slots=True)
class LyricsUpdateReport:
    updates: tuple[LyricsUpdate, ...]
    identified_tracks: int
    unidentified_tracks: int
    requests: int
    strategy: str
    warnings: tuple[str, ...] = ()
    recognised_tracks: int = 0  # identified during this check (no stored identity)
    skipped: tuple[SkippedTrack, ...] = ()

    @property
    def actionable(self) -> tuple[LyricsUpdate, ...]:
        return tuple(update for update in self.updates if update.actionable)

    @property
    def preselected(self) -> tuple[LyricsUpdate, ...]:
        return tuple(update for update in self.updates if update.preselected)

    def count(self, kind: LyricsUpdateKind) -> int:
        return sum(update.kind is kind for update in self.updates)

    @property
    def summary(self) -> str:
        parts = [
            f"{len(self.actionable)} update{'s' if len(self.actionable) != 1 else ''} available",
            f"{self.count(LyricsUpdateKind.CURRENT)} up to date",
        ]
        no_site = self.count(LyricsUpdateKind.NO_SITE_LYRICS)
        if no_site:
            parts.append(f"{no_site} without lyrics on the site")
        failed = self.count(LyricsUpdateKind.FAILED) + self.count(LyricsUpdateKind.NOT_IN_CATALOGUE)
        if failed:
            parts.append(f"{failed} could not be checked")
        if self.unidentified_tracks:
            parts.append(f"{self.unidentified_tracks} skipped: not recognised in the catalogue")
        return " · ".join(parts)


@dataclass(frozen=True, slots=True)
class LyricsApplyItem:
    path: Path
    updated: bool
    message: str
    lrc_path: Path | None = None


@dataclass(frozen=True, slots=True)
class LyricsApplyResult:
    items: tuple[LyricsApplyItem, ...]
    backup_path: Path | None
    rmpc_notified: int = 0
    warnings: tuple[str, ...] = ()

    @property
    def updated(self) -> int:
        return sum(item.updated for item in self.items)

    @property
    def failed(self) -> int:
        return sum(not item.updated for item in self.items)


ProgressCallback = Callable[[str, int, int], None]


@dataclass(slots=True)
class LyricsUpdateDependencies:
    snapshot_provider: Callable[..., LibrarySnapshot] = get_library_snapshot
    song_fetcher: Callable[[Settings, int], dict[str, Any]] = get_song
    page_fetcher: Callable[..., dict[str, Any]] = search_songs
    sleeper: Callable[[float], None] = time.sleep
    embedder: Callable[[Path, list[tuple[str, int]], str], str] = embed_lyrics
    verifier: Callable[[Path], tuple[bool, str]] = verify_file
    lrc_writer: Callable[[Path, list[tuple[str, int]], dict[str, Any]], Path] = write_lrc
    hasher: Callable[[Path], str] = sha256_file
    backup_root_factory: Callable[[], Path] = make_backup_root
    backup_writer: Callable[[Path, Path, Path], Path] = backup_file
    restorer: Callable[[Path, Path], None] = restore_file
    manifest_writer: Callable[[Path, list[dict[str, Any]]], None] = write_manifest
    rmpc_notifier: Callable[[list[Path]], int] = notify_rmpc_index
    session_assets_loader: Callable[[Settings], Sequence[Any]] | None = None
    era_loader: Callable[[Settings], Mapping[str, str]] | None = None


def _load_session_assets(settings: Settings) -> Sequence[Any]:
    from .session_media import load_session_index

    return load_session_index(settings).assets


def _load_eras(settings: Settings) -> Mapping[str, str]:
    from .session_media import era_descriptions

    return era_descriptions(settings)


# --------------------------------------------------------------------------
# Reading what is on disk


def _normalize_text(value: str) -> str:
    return "\n".join(line.rstrip() for line in value.replace("\r\n", "\n").replace("\r", "\n").strip().split("\n"))


def _site_lyrics(record: Mapping[str, Any], word_mode: str = WORD_MODE_LINE) -> tuple[SyncedLines, str, SyncedLines]:
    """(synced lines 999 writes, plain text, the site's own synced lines)."""

    raw = tuple(parse_synced_lyrics(str(record.get("synced_lyrics") or "")))
    plain = str(record.get("lyrics") or "")
    if is_word_timed(plain.splitlines()):
        plain = "\n".join(strip_word_stamps(line) for line in plain.splitlines())
    return site_synced_lines(raw, word_mode), plain, raw


def _read_sidecar(path: Path) -> SyncedLines | None:
    sidecar = sidecar_lrc_path(path)
    try:
        raw = sidecar.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return ()
    return tuple(parse_synced_lyrics(raw))


@dataclass(frozen=True, slots=True)
class _Embedded:
    synced: SyncedLines | None = None  # managed MP3 SYLT
    plain: str | None = None  # managed MP3 USLT or FLAC/M4A lyric field


def _read_embedded(path: Path) -> _Embedded:
    if is_flac(path):
        values = [str(value) for value in FLAC(path).get("lyrics", [])]
        return _Embedded(plain="\n".join(values) if values else None)
    if is_m4a(path):
        values = [str(value) for value in MP4(path).get("\xa9lyr", [])]
        return _Embedded(plain="\n".join(values) if values else None)
    try:
        tag = ID3(path)
    except ID3NoHeaderError:
        return _Embedded()
    sylt = [frame for frame in tag.getall("SYLT") if getattr(frame, "desc", "") == DESCRIPTION]
    uslt = [frame for frame in tag.getall("USLT") if getattr(frame, "desc", "") == DESCRIPTION]
    synced = tuple((str(text), int(ms)) for frame in sylt for text, ms in frame.text) if sylt else None
    plain = "\n".join(str(frame.text or "") for frame in uslt) if uslt else None
    return _Embedded(synced=synced, plain=plain)


def _centiseconds(lines: Iterable[tuple[str, int]]) -> tuple[tuple[str, int], ...]:
    # LRC stores centiseconds; compare at the precision that is written.
    return tuple((text, max(0, int(round(ms / 10)))) for text, ms in lines)


def _timing_changes(old: Sequence[tuple[str, int]], new: Sequence[tuple[str, int]]) -> int:
    if [text for text, _ in old] != [text for text, _ in new]:
        return 0
    return sum(a != b for (_, a), (_, b) in zip(old, new))


def compare_track(
    path: Path, record: Mapping[str, Any], word_mode: str = WORD_MODE_LINE
) -> tuple[LyricsUpdateKind, dict[str, Any]]:
    """Compare one file with a catalogue record. Read-only.

    In the default line mode, word-for-word lyrics from the site are compared
    and written as line timing, so an existing line-synced .lrc is never
    replaced with word timing. If the words already match, the word timing is
    offered on its own as ``WORD_TIMED`` (not preselected, .lrc only).
    """

    word_mode = normalize_word_mode(word_mode)
    synced, plain, site_raw = _site_lyrics(record, word_mode)
    plain_norm = _normalize_text(plain)
    if not synced and not plain_norm:
        if not site_raw:
            return LyricsUpdateKind.NO_SITE_LYRICS, {}

    embedded = _read_embedded(path)
    sidecar = _read_sidecar(path)
    local_word = bool(sidecar) and is_word_timed(sidecar)
    tagged = is_flac(path) or is_m4a(path)

    # What 999 would embed today (see lyrics.engine.embed_lyrics).
    embedded_changed = False
    embedded_present = False
    if tagged:
        expected = plain_norm or _normalize_text("\n".join(text for text, _ in synced))
        embedded_present = bool(embedded.plain and embedded.plain.strip())
        embedded_changed = _normalize_text(embedded.plain or "") != expected
    elif synced:
        embedded_present = bool(embedded.synced) or bool(embedded.plain and embedded.plain.strip())
        embedded_changed = tuple(embedded.synced or ()) != synced
    elif embedded.synced:
        # The site dropped its timing; never downgrade a synced file to plain.
        embedded_present = True
    else:
        embedded_present = bool(embedded.plain and embedded.plain.strip())
        embedded_changed = _normalize_text(embedded.plain or "") != plain_norm

    lrc_changed = bool(synced) and (sidecar is None or _centiseconds(sidecar) != _centiseconds(synced))

    if not embedded_changed and not lrc_changed:
        site_word = word_mode == WORD_MODE_LINE and is_word_timed(site_raw)
        if site_word and sidecar and _centiseconds(sidecar) != _centiseconds(site_raw):
            # Same lyrics line by line; word timing is only an optional extra.
            return LyricsUpdateKind.WORD_TIMED, {
                "embedded_changed": False,
                "lrc_changed": True,
                "diff": (),
                "synced": site_raw,
                "plain": plain,
            }
        return LyricsUpdateKind.CURRENT, {}

    # Build a readable text diff, preferring the richest local source.
    if sidecar:
        old_lines = [strip_word_stamps(text) for text, _ in sidecar] if local_word else [text for text, _ in sidecar]
        old_timed: Sequence[tuple[str, int]] = _centiseconds(sidecar)
    elif embedded.synced:
        old_lines = [text for text, _ in embedded.synced]
        old_timed = _centiseconds(embedded.synced)
    else:
        old_lines = [line.strip() for line in _normalize_text(embedded.plain or "").split("\n") if line.strip()]
        old_timed = ()
    new_lines = [text for text, _ in synced] if synced else [
        line.strip() for line in plain_norm.split("\n") if line.strip()
    ]
    diff = tuple(
        line
        for line in difflib.unified_diff(old_lines, new_lines, "on disk", "on site", n=1, lineterm="")
        if not line.startswith(("---", "+++"))
    )
    added = sum(line.startswith("+") for line in diff)
    removed = sum(line.startswith("-") for line in diff)
    timing = _timing_changes(old_timed, _centiseconds(synced)) if synced and old_timed else 0

    if not old_lines and not embedded_present:
        kind = LyricsUpdateKind.ADDED
    elif synced and not old_timed:
        # The file only has plain lyrics (or none timed) and the site now has
        # synced lyrics: an upgrade, whether or not the words changed too.
        kind = LyricsUpdateKind.SYNCED
    elif sidecar is None and synced and not embedded_changed:
        kind = LyricsUpdateKind.ADDED  # only the .lrc is missing
    elif added or removed:
        kind = LyricsUpdateKind.CHANGED
    else:
        kind = LyricsUpdateKind.TIMING
    return kind, {
        "embedded_changed": embedded_changed,
        "lrc_changed": lrc_changed,
        "diff": diff,
        "lines_added": added,
        "lines_removed": removed,
        "timing_changes": timing,
        "synced": synced,
        "plain": plain,
        "replaces_word_timing": local_word and lrc_changed and not is_word_timed(synced),
    }


# --------------------------------------------------------------------------
# Fetching catalogue records efficiently


def fetch_song_records(
    settings: Settings,
    song_ids: Sequence[str],
    *,
    dependencies: LyricsUpdateDependencies | None = None,
    progress: ProgressCallback | None = None,
    per_song_limit: int = PER_SONG_LIMIT,
) -> tuple[dict[str, Mapping[str, Any]], dict[str, str], int, str]:
    """Return fresh records for ``song_ids`` using the cheapest request pattern.

    Small sets are fetched one song at a time. Larger sets walk the catalogue
    in ``CATALOGUE_PAGE_SIZE`` pages (refreshing the shared page cache other
    screens reuse) and stop as soon as every wanted song has been seen.
    """

    dependencies = dependencies or LyricsUpdateDependencies()
    wanted = list(dict.fromkeys(str(song_id) for song_id in song_ids))
    records: dict[str, Mapping[str, Any]] = {}
    errors: dict[str, str] = {}
    requests = 0
    strategy = "per-song"

    if len(wanted) > per_song_limit:
        strategy = "catalogue pages"
        remaining = set(wanted)
        page = 1
        estimated_pages = 0
        while remaining and page <= MAX_CATALOGUE_PAGES:
            if progress:
                progress("Reading catalogue page", page, estimated_pages or page)
            try:
                data = dependencies.page_fetcher(
                    settings, "", page=page, page_size=CATALOGUE_PAGE_SIZE, refresh=True
                )
            except Exception as exc:  # fall back to per-song for whatever is left
                errors["__catalogue__"] = str(exc) or type(exc).__name__
                break
            requests += 1
            if not isinstance(data, Mapping):
                break
            try:
                estimated_pages = max(1, math.ceil(int(data.get("count") or 0) / CATALOGUE_PAGE_SIZE))
            except (TypeError, ValueError):
                estimated_pages = page
            for record in data.get("results") or ():
                if isinstance(record, Mapping) and str(record.get("id")) in remaining:
                    records[str(record.get("id"))] = record
                    remaining.discard(str(record.get("id")))
            if not data.get("next"):
                break
            page += 1
        leftovers = [song_id for song_id in wanted if song_id not in records]
        # Songs absent from a complete walk are reported, not re-fetched one
        # by one, unless the walk itself failed.
        if "__catalogue__" not in errors:
            for song_id in leftovers:
                errors[song_id] = "not found in the catalogue"
            return records, errors, requests, strategy
        errors.pop("__catalogue__")
        wanted = leftovers
        strategy = "catalogue pages + per-song"

    for index, song_id in enumerate(wanted, start=1):
        if progress:
            progress("Fetching song", index, len(wanted))
        try:
            numeric = int(song_id)
        except ValueError:
            errors[song_id] = "invalid catalogue id"
            continue
        if requests:
            dependencies.sleeper(max(0.0, float(getattr(settings, "delay", 0) or 0)))
        try:
            record = dependencies.song_fetcher(settings, numeric)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            errors[song_id] = "not found in the catalogue" if "404" in message else message
        else:
            records[song_id] = record
        requests += 1
    return records, errors, requests, strategy


# --------------------------------------------------------------------------
# Public API


def check_lyrics_updates(
    settings: Settings,
    *,
    snapshot: LibrarySnapshot | None = None,
    state_file: Path = STATE_FILE,
    selected_paths: Sequence[Path] = (),
    dependencies: LyricsUpdateDependencies | None = None,
    progress: ProgressCallback | None = None,
) -> LyricsUpdateReport:
    """Compare every recognisable local track with the catalogue. Never writes.

    Tracks with a stored catalogue identity are checked directly. Tracks
    without one (never identified, or whose tags were edited since) are
    recognised against the whole catalogue by their hosted filename, or by
    title plus length; see :mod:`catalogue_identity`. Anything that does not
    point at exactly one song is skipped.
    """

    dependencies = dependencies or LyricsUpdateDependencies()
    if snapshot is None:
        if progress:
            progress("Reading library", 0, 0)
        snapshot = dependencies.snapshot_provider(settings, state_file=state_file)
    tracks: list[LibraryTrack] = list(snapshot.tracks)
    if selected_paths:
        selected = {Path(path).resolve() for path in selected_paths}
        tracks = [track for track in tracks if track.path.resolve() in selected]
    identified = [track for track in tracks if track.catalogue_id is not None]
    unknown = [track for track in tracks if track.catalogue_id is None]
    warnings = list(snapshot.warnings)

    song_ids: dict[Path, str] = {track.path: str(track.catalogue_id) for track in identified}
    methods: dict[Path, str] = {}
    reasons: dict[Path, str] = {}
    records: dict[str, Mapping[str, Any]] = {}
    errors: dict[str, str] = {}
    requests = 0
    strategy = "per-song"

    if unknown:
        # Recognising songs needs the whole catalogue; the same walk then
        # supplies fresh records for the already-identified songs too.
        strategy = "full catalogue"
        try:
            catalogue, requests = load_catalogue_records(
                settings, page_fetcher=dependencies.page_fetcher, progress=progress
            )
        except Exception as exc:
            catalogue = []
            warnings.append(f"Could not read the catalogue to recognise songs: {str(exc) or type(exc).__name__}")
        index = CatalogueIndex(catalogue)
        records = dict(index.records)
        tolerance = float(getattr(settings, "duration_tolerance", 3.0) or 3.0)
        for position, track in enumerate(unknown, start=1):
            if progress:
                progress("Recognising songs", position, len(unknown))
            if not index:
                break
            match = index.identify(
                track.path,
                titles=(track.title,) if track.title else (),
                duration=track.duration_seconds,
                tolerance=tolerance,
            )
            if match is not None:
                song_ids[track.path] = match.song_id
                methods[track.path] = match.method
            else:
                reasons[track.path] = index.explain(
                    track.path,
                    titles=(track.title,) if track.title else (),
                    duration=track.duration_seconds,
                    tolerance=tolerance,
                )
        leftovers = [track for track in unknown if track.path not in song_ids]
        if leftovers and index:
            assets_loader = dependencies.session_assets_loader
            if assets_loader is None and dependencies.page_fetcher is search_songs:
                assets_loader = _load_session_assets
            try:
                assets = list(assets_loader(settings)) if assets_loader is not None else []
                eras = dict((dependencies.era_loader or _load_eras)(settings)) if assets else {}
            except Exception as exc:
                assets, eras = [], {}
                warnings.append(f"Could not read the site's session edits: {str(exc) or type(exc).__name__}")
            for track in leftovers if assets else ():
                match = identify_session_edit(index, track.path, assets, eras)
                if match is not None:
                    song_ids[track.path] = match.song_id
                    methods[track.path] = match.method
                    reasons.pop(track.path, None)
        missing = list(dict.fromkeys(song_id for song_id in song_ids.values() if song_id not in records))
        if missing:
            # Only songs a partial or failed walk did not cover; ask for each.
            fetched, errors, extra, _ = fetch_song_records(
                settings, missing, dependencies=dependencies, progress=progress,
                per_song_limit=len(missing),
            )
            records.update(fetched)
            requests += extra
    elif identified:
        records, errors, requests, strategy = fetch_song_records(
            settings,
            [str(track.catalogue_id) for track in identified],
            dependencies=dependencies,
            progress=progress,
        )

    checked = [track for track in tracks if track.path in song_ids]
    state_files = read_state_file(state_file).get("files", {})
    if not isinstance(state_files, Mapping):
        state_files = {}
    relative_paths = tuple(track.relative_path for track in snapshot.tracks)
    updates: list[LyricsUpdate] = []
    for index_position, track in enumerate(checked, start=1):
        if progress:
            progress("Comparing lyrics", index_position, len(checked))
        song_id = song_ids[track.path]
        record = records.get(song_id)
        base = {
            "path": track.path,
            "reference": track.reference,
            "title": str((record or {}).get("name") or track.matched_title or track.title),
            "song_id": song_id,
            "identity_method": methods.get(track.path),
        }
        if record is None:
            error = errors.get(song_id, "no catalogue response")
            kind = LyricsUpdateKind.NOT_IN_CATALOGUE if error == "not found in the catalogue" else LyricsUpdateKind.FAILED
            updates.append(LyricsUpdate(kind=kind, error=error, **base))
            continue
        try:
            content = file_fingerprint(track.path)
            sidecar = sidecar_lrc_path(track.path)
            sidecar_print = file_fingerprint(sidecar) if sidecar.is_file() else None
            kind, details = compare_track(track.path, record, getattr(settings, "word_lyrics", WORD_MODE_LINE))
        except Exception as exc:
            updates.append(LyricsUpdate(kind=LyricsUpdateKind.FAILED, error=str(exc), **base))
            continue
        own_version = None
        if kind.actionable and kind is not LyricsUpdateKind.ADDED:
            _, entry = resolve_state_entry(state_files, track.relative_path, relative_paths)
            own_version = own_lyrics(
                track.path, record, entry, duration=track.duration_seconds,
                tolerance=float(getattr(settings, "duration_tolerance", 3.0) or 3.0),
            )
        updates.append(
            LyricsUpdate(
                kind=kind,
                own_version=own_version,
                record=dict(record),
                content_fingerprint=content,
                sidecar_fingerprint=sidecar_print,
                **base,
                **details,
            )
        )

    order = {kind: position for position, kind in enumerate(LyricsUpdateKind)}
    updates.sort(key=lambda update: (update.own_version is not None, order[update.kind], update.title.casefold()))
    return LyricsUpdateReport(
        tuple(updates),
        len(checked),
        len(tracks) - len(checked),
        requests,
        strategy,
        tuple(warnings),
        recognised_tracks=len(methods),
        skipped=tuple(
            SkippedTrack(track.path, track.reference, reasons.get(track.path, "the catalogue could not be read"))
            for track in tracks
            if track.path not in song_ids
        ),
    )


def _state_lyric_type(path: Path, synced: bool) -> str:
    if is_flac(path):
        return "FLAC_LYRICS_SYNCED" if synced else "FLAC_LYRICS_PLAIN"
    if is_m4a(path):
        return "M4A_LYRICS_SYNCED" if synced else "M4A_LYRICS_PLAIN"
    return "SYLT" if synced else "USLT"


def apply_lyrics_updates(
    settings: Settings,
    updates: Iterable[LyricsUpdate],
    *,
    state_file: Path = STATE_FILE,
    dependencies: LyricsUpdateDependencies | None = None,
    progress: ProgressCallback | None = None,
) -> LyricsApplyResult:
    """Write the selected corrections with backup, verification and rollback."""

    dependencies = dependencies or LyricsUpdateDependencies()
    selected = [update for update in updates if update.actionable]
    if not selected:
        return LyricsApplyResult((), None)

    music_dir = Path(settings.music_dir)
    state = read_state_file(state_file)
    state_files = state.setdefault("files", {})
    backup_root: Path | None = None
    manifest: list[dict[str, Any]] = []
    items: list[LyricsApplyItem] = []
    written_lrc: list[Path] = []
    state_changed = False

    for index, update in enumerate(selected, start=1):
        if progress:
            progress("Updating lyrics", index, len(selected))
        path = update.path
        sidecar = sidecar_lrc_path(path)
        try:
            if file_fingerprint(path) != update.content_fingerprint or (
                (file_fingerprint(sidecar) if sidecar.is_file() else None) != update.sidecar_fingerprint
            ):
                items.append(LyricsApplyItem(path, False, "changed since the check; check again"))
                continue
            relative = path.relative_to(music_dir)
            state_key, entry = resolve_state_entry(state_files, relative)
            hash_before = dependencies.hasher(path)
            if update.identity_method is not None:
                # Recognised during the check; the unchanged fingerprint above
                # proves this is the file that was recognised. Its old record
                # (if any) belonged to different bytes, so start a fresh one.
                entry = {
                    key: value
                    for key, value in (entry or {}).items()
                    if key not in {"lyric_type", "lrc", IDENTITY_SOURCE_FIELD, IDENTITY_LOCK_FIELD, "catalogue_checked_at", "catalogue_check_version"}
                }
                song_id: int | str = int(update.song_id) if update.song_id.isdigit() else update.song_id
                entry.update({"song_id": song_id, IDENTITY_SOURCE_FIELD: update.identity_method})
                state_key = str(relative)
            elif entry is None or entry.get("sha256") != hash_before:
                items.append(LyricsApplyItem(path, False, "library state changed; refresh the Library first"))
                continue
        except (OSError, ValueError) as exc:
            items.append(LyricsApplyItem(path, False, str(exc)))
            continue

        backup: Path | None = None
        try:
            if backup_root is None:
                backup_root = dependencies.backup_root_factory()
            save_lyrics(path, backup_root, music_dir)
            verification = "embedded lyrics unchanged"
            if update.embedded_changed:
                # A full copy, only until the new file is known to be good.
                backup = dependencies.backup_writer(path, backup_root, music_dir)
                try:
                    dependencies.embedder(path, list(update.synced), update.plain)
                    valid, verification = dependencies.verifier(path)
                    if not valid:
                        raise RuntimeError(f"verification failed: {verification}")
                except Exception:
                    dependencies.restorer(backup, path)
                    discard_copy(backup, backup_root)
                    raise
                discard_copy(backup, backup_root)
            lrc_path: Path | None = None
            if update.lrc_changed and update.synced:
                lrc_path = dependencies.lrc_writer(path, list(update.synced), dict(update.record))
                written_lrc.append(lrc_path)
        except Exception as exc:
            items.append(LyricsApplyItem(path, False, f"not updated: {exc}"))
            continue

        new_entry = dict(entry)
        new_entry.update({"sha256": dependencies.hasher(path), "updated": now_iso()})
        if update.embedded_changed:
            new_entry["lyric_type"] = _state_lyric_type(path, bool(update.synced))
        if lrc_path is not None:
            new_entry["lrc"] = str(lrc_path)
            new_entry[LYRICS_FIELD] = lyrics_hash(path)
        if update.record.get("name"):
            new_entry["api_name"] = update.record.get("name")
        state_files[state_key or str(relative)] = new_entry
        state_changed = True
        manifest.append(
            {
                "file": str(path),
                "sha256_before": hash_before,
                "purpose": "lyrics update",
            }
        )
        items.append(LyricsApplyItem(path, True, f"{update.summary}; {verification}", lrc_path))

    if backup_root is not None:
        dependencies.manifest_writer(backup_root, manifest)
    warnings: list[str] = []
    if state_changed:
        write_state_file(state_file, state)
    notified = 0
    if written_lrc:
        try:
            notified = dependencies.rmpc_notifier(written_lrc)
        except Exception as exc:
            warnings.append(f"rmpc notification failed: {exc}")
    return LyricsApplyResult(tuple(items), backup_root, notified, tuple(warnings))
