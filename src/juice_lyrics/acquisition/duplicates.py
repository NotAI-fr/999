from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from ..library.matching import named_variants
from ..library.scanner import walk_music
from .models import AcquisitionItem
from .same_title import KnownSongs

# Only real audio files count as "already have it". Without this a leftover
# ``Song.lrc`` (or any other file named like the song) blocked the download.
AUDIO_SUFFIXES = frozenset({".mp3", ".flac", ".m4a", ".wav", ".ogg", ".opus", ".aac"})


def scan_library_files(root: Path) -> tuple[Path, ...]:
    """List audio files under ``root`` once, for reuse across many checks."""

    root = Path(root)
    if not root.is_dir():
        return ()
    found: list[Path] = []
    for path in walk_music(root):
        if path.suffix.lower() not in AUDIO_SUFFIXES:
            continue
        try:
            if path.is_file():
                found.append(path)
        except OSError:
            continue
    return tuple(found)


@dataclass(frozen=True, slots=True)
class DuplicateMatch:
    """A local file that confidently represents the requested resource."""

    path: Path
    reason: str


def _normalize_title(text: str) -> str:
    text = str(text).lower().replace("’", "'")
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"\[[^]]*\]", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _version(text: str) -> int | None:
    match = re.search(r"(?:\(|\[)?v(\d+)(?:\)|\])?", str(text), flags=re.I)
    return int(match.group(1)) if match else None


def _sha256(path: Path, chunk_size: int = 1024 * 128) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _candidate_version(path: Path) -> int | None:
    return _version(path.stem)


_SESSION_EDIT_TAG = re.compile(r"[\(\[\{]\s*(?:session edit|sessions)\s*[\)\]\}]", re.I)
_SESSION_FILES_TAG = re.compile(
    r"[\(\[\{]\s*(?:pro ?tools|logic|multi-track stems|trackouts|album deliverables)\s*[\)\]\}]",
    re.I,
)


def _session_variant(text: str) -> str | None:
    """Tell session edits and studio session archives apart from the song itself.

    ``_normalize_title`` drops bracketed tags, so without this
    ``Lucid Dreams [Session Edit].mp3`` would count as a copy of
    ``Lucid Dreams.mp3`` (and the other way round).
    """

    if _SESSION_FILES_TAG.search(text):
        return "files"
    if _SESSION_EDIT_TAG.search(text):
        return "edit"
    return None


def _title_matches(item: AcquisitionItem, path: Path) -> bool:
    wanted = _normalize_title(item.title)
    candidate = _normalize_title(path.stem)
    if not wanted or wanted != candidate:
        return False
    # _normalize_title drops bracketed tags, so compare words like remix, demo
    # or instrumental separately: those are different recordings.
    if named_variants(item.title) != named_variants(path.stem):
        return False
    if _session_variant(item.title) != _session_variant(path.stem):
        return False
    if path.suffix.lower() == ".zip" and _session_variant(item.title) != "files":
        return False

    wanted_version = _version(item.metadata.get("version", item.title))
    candidate_version = _candidate_version(path)
    return wanted_version == candidate_version


def find_duplicate(
    item: AcquisitionItem,
    *,
    search_dir: Path | None = None,
    files: Sequence[Path] | None = None,
    known: KnownSongs | None = None,
) -> DuplicateMatch | None:
    """Find a local file that is confidently the same acquisition target.

    The detector deliberately prefers strong evidence:

    1. matching SHA-256 when the API supplied one;
    2. the exact destination path when its expected size/checksum agrees;
    3. the same filename anywhere under the search directory;
    4. an exact normalized title with an exact version match.

    Pass ``files`` (from :func:`scan_library_files`) when checking many items
    against the same library so the directory tree is walked only once.

    A file that 999 knows as another song of the site never counts, also not when
    both songs have the same title. ``known`` says which song each file is.

    It never treats ``v1`` and ``v2`` as duplicates, and it ignores ``.part``
    files left by interrupted downloads.
    """

    destination = item.destination
    root = Path(search_dir) if search_dir is not None else destination.parent
    if files is None:
        if not root.is_dir():
            return None
        files = scan_library_files(root)
    candidates: Iterable[Path] = files
    known = known or KnownSongs(root)

    expected_hash = item.expected_sha256.lower() if item.expected_sha256 else None
    expected_size = item.expected_size

    # A checksum is the strongest possible identity signal. It can find a
    # duplicate even when the local filename was changed.
    if expected_hash:
        for path in candidates:
            if path == destination:
                continue
            try:
                if _sha256(path) == expected_hash:
                    return DuplicateMatch(path, "matching SHA-256 checksum")
            except OSError:
                continue

    # An existing destination is a duplicate only when it is consistent with
    # the supplied size/checksum metadata. Otherwise the downloader should be
    # allowed to report the destination as a conflict rather than silently
    # skipping a potentially bad file.
    if destination.is_file() and not known.is_other_song(destination, item.identifier):
        if expected_size is not None and destination.stat().st_size != expected_size:
            return None
        if expected_hash and _sha256(destination) != expected_hash:
            return None
        return DuplicateMatch(destination, "matching destination path")

    # The exact catalogue filename in a sub-folder (for example after the
    # user sorted downloads into era folders) is the same file.
    wanted_name = destination.name.casefold()
    for path in candidates:
        if path.name.casefold() != wanted_name or path == destination:
            continue
        try:
            if expected_size is not None and path.stat().st_size != expected_size:
                continue
        except OSError:
            continue
        if known.is_other_song(path, item.identifier):
            continue
        return DuplicateMatch(path, "matching filename")

    # Finally, look for a file with the same canonical title/version. This
    # catches renamed or relocated files without confusing release variants.
    for path in candidates:
        if not _title_matches(item, path):
            continue
        try:
            if expected_size is not None and path.stat().st_size != expected_size:
                continue
        except OSError:
            continue
        if known.is_other_song(path, item.identifier):
            continue
        return DuplicateMatch(path, "matching normalized title and version")

    return None
