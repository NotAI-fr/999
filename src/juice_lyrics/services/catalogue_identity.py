"""Identify local files against the whole catalogue, without guessing.

Every file in a typical 999 library came from the site, but its tags (and so
its bytes and SHA-256) may have been edited since. Identity therefore cannot
rely on the stored hash alone. This module walks the catalogue once (about
30 cached page requests) and identifies a file only when the evidence points
at exactly one catalogue song:

1. **Hosted filename** - the file still has the name the site serves it
   under (``path``'s last part). Unique filename, or one that becomes unique
   once the duration is checked, is a confident identity. A known duration
   that disagrees always refuses. Songs listed twice with identical lyrics
   (album and singles folders) count as one.
2. **Title** - the filename or title tag equals the song's name or one of
   its other names (``track_titles``), with the same version (``v2``) and
   the same variant words (remix, live, ...). Both durations must be known
   and agree, and exactly one song may remain.

Anything else stays unidentified: Unknown is always better than a wrong
match, because lyrics written to the wrong song are worse than none.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ..api.client import search_songs
from ..config.settings import Settings
from ..library.matching import named_variants, parse_length, strip_feature_credit, strip_version

CATALOGUE_PAGE_SIZE = 100
MAX_CATALOGUE_PAGES = 200
# The site shows lengths as whole seconds ("4:29"), so allow one extra second.
LENGTH_ROUNDING_SECONDS = 1.0

IDENTITY_BY_FILENAME = "catalogue filename"
IDENTITY_BY_TITLE = "catalogue title"

PageFetcher = Callable[..., dict[str, Any]]
ProgressCallback = Callable[[str, int, int], None]


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text)).replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", text).strip().casefold()


def filename_key(name: str) -> str:
    """Compare filenames by stem, ignoring case, spacing and extension."""

    return _fold(PurePosixPath(str(name)).stem)


def title_key(title: str) -> str:
    """Core title without version, feature credits or bracketed edition text."""

    text = strip_feature_credit(strip_version(str(title)))
    text = _fold(text)
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}", " ", text)
    text = text.replace("'", "").replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


_VERSION = re.compile(r"[\[({]\s*v(\d+)\s*[\])}]|\sv(\d+)\s*$", re.I)


def _version(text: str) -> int | None:
    match = _VERSION.search(str(text))
    return int(match.group(1) or match.group(2)) if match else None


def _record_names(record: Mapping[str, Any]) -> list[str]:
    names = [str(record.get("name") or "")]
    titles = record.get("track_titles")
    if isinstance(titles, (list, tuple)):
        names.extend(str(title) for title in titles if title)
    return [name for name in dict.fromkeys(names) if name.strip()]


def _record_seconds(record: Mapping[str, Any]) -> float | None:
    return parse_length(str(record.get("length") or ""))


@dataclass(frozen=True, slots=True)
class CatalogueMatch:
    record: Mapping[str, Any]
    method: str

    @property
    def song_id(self) -> str:
        return str(self.record.get("id"))

    @property
    def name(self) -> str:
        return str(self.record.get("name") or "")


def _same_lyrics(records: Sequence[Mapping[str, Any]]) -> bool:
    """True when every record would write exactly the same lyrics.

    The site lists some released songs twice (album folder and Singles &
    Features folder) with the same file name, length and lyrics. Picking
    either is then harmless for lyrics, so the duplicate need not block.
    """

    def lyrics(record: Mapping[str, Any]) -> tuple[str, str]:
        return (
            str(record.get("synced_lyrics") or "").strip(),
            str(record.get("lyrics") or "").strip(),
        )

    first = lyrics(records[0])
    return any(first) and all(lyrics(record) == first for record in records[1:])


def _pick(records: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    if len(records) == 1:
        return records[0]
    if len(records) > 1 and _same_lyrics(records):
        return min(records, key=lambda record: str(record.get("id")))
    return None


def _duration_agrees(local: float | None, catalogue: float | None, tolerance: float) -> bool | None:
    """True/False when both are known, None when either is unknown."""

    if local is None or catalogue is None:
        return None
    return abs(local - catalogue) <= tolerance + LENGTH_ROUNDING_SECONDS


# Users trim silence or an outro off the END of songs (never the start, so
# synced timestamps stay valid). A shorter local file can still be the song,
# as long as at least this share of it remains.
MIN_TRIMMED_SHARE = 0.5


def _trimmed_from(local: float | None, catalogue: float | None, tolerance: float) -> bool:
    """True when the local file could be the catalogue recording cut short at the end."""

    if local is None or catalogue is None:
        return False
    return catalogue - local > tolerance + LENGTH_ROUNDING_SECONDS and local >= catalogue * MIN_TRIMMED_SHARE


class CatalogueIndex:
    """Lookup tables over every catalogue record that has hosted media."""

    def __init__(self, records: Iterable[Mapping[str, Any]]) -> None:
        self.records: dict[str, Mapping[str, Any]] = {}
        self._by_filename: dict[str, list[str]] = {}
        self._by_title: dict[str, list[str]] = {}
        for record in records:
            if not isinstance(record, Mapping) or record.get("id") is None:
                continue
            song_id = str(record.get("id"))
            self.records[song_id] = record
            path = str(record.get("path") or "").strip()
            if not path:
                continue  # unsurfaced / session-only entries: nothing to have downloaded
            key = filename_key(PurePosixPath(path).name)
            if key:
                self._by_filename.setdefault(key, []).append(song_id)
            for name in _record_names(record):
                if key := title_key(name):
                    self._by_title.setdefault(key, []).append(song_id)

    def __len__(self) -> int:
        return len(self.records)

    def get(self, song_id: object) -> Mapping[str, Any] | None:
        return self.records.get(str(song_id))

    def identify(
        self,
        path: Path,
        *,
        titles: Sequence[str] = (),
        duration: float | None,
        tolerance: float,
    ) -> CatalogueMatch | None:
        by_name = self._by_hosted_filename(path, duration, tolerance)
        if by_name is not None:
            return by_name
        if self._by_filename.get(filename_key(path.name)):
            # The hosted filename exists but did not single out one song (or
            # its duration disagrees). Titles cannot do better than that.
            return None
        found: dict[str, Mapping[str, Any]] = {}
        for title in dict.fromkeys([path.stem, *titles]):
            record = self._by_title_key(title, duration, tolerance)
            if record is None:
                continue
            found[str(record.get("id"))] = record
        record = _pick(list(found.values()))
        return CatalogueMatch(record, IDENTITY_BY_TITLE) if record is not None else None

    def explain(
        self,
        path: Path,
        *,
        titles: Sequence[str] = (),
        duration: float | None,
        tolerance: float,
    ) -> str:
        """Say in plain words why :meth:`identify` did not recognise a file."""

        def seconds(value: float | None) -> str:
            if value is None:
                return "unknown length"
            whole = int(round(value))
            return f"{whole // 60}:{whole % 60:02d}"

        def describe(song_ids: Iterable[str]) -> str:
            shown = []
            for song_id in list(song_ids)[:4]:
                record = self.records[song_id]
                shown.append(f"{record.get('name') or '?'} (id {song_id}, {seconds(_record_seconds(record))})")
            return "; ".join(shown)

        local = f"your file is {seconds(duration)}"
        ids = list(dict.fromkeys(self._by_filename.get(filename_key(path.name), ())))
        if len(ids) == 1:
            return f"site file with this name has a different length: {describe(ids)}, {local}"
        if ids:
            return f"{len(ids)} site songs share this file name and length does not single one out: {describe(ids)}; {local}"
        if duration is None:
            return "no site file has this name, and the length of your file could not be read"
        candidates: dict[str, None] = {}
        for title in dict.fromkeys([path.stem, *titles]):
            key = title_key(title)
            for song_id in self._by_title.get(key, ()) if key else ():
                candidates[song_id] = None
        if not candidates:
            return "no site song has this file name, title or other name"
        agreeing = [
            song_id for song_id in candidates
            if _duration_agrees(duration, _record_seconds(self.records[song_id]), tolerance)
        ]
        if not agreeing:
            return f"same title on the site but no length match: {describe(candidates)}; {local}"
        return f"title fits more than one site song (or a different version/variant): {describe(agreeing)}; {local}"

    def _by_hosted_filename(self, path: Path, duration: float | None, tolerance: float) -> CatalogueMatch | None:
        ids = list(dict.fromkeys(self._by_filename.get(filename_key(path.name), ())))
        if not ids:
            return None
        lengths = {song_id: _record_seconds(self.records[song_id]) for song_id in ids}
        verdicts = {song_id: _duration_agrees(duration, lengths[song_id], tolerance) for song_id in ids}
        if len(ids) == 1:
            if verdicts[ids[0]] is False and not _trimmed_from(duration, lengths[ids[0]], tolerance):
                return None
        else:
            agreeing = [song_id for song_id, verdict in verdicts.items() if verdict is True]
            # Only when no listing has the file's length may a cut-short one
            # decide, and then only if it is the single possibility.
            ids = agreeing or [song_id for song_id in ids if _trimmed_from(duration, lengths[song_id], tolerance)]
        record = _pick([self.records[song_id] for song_id in ids])
        return CatalogueMatch(record, IDENTITY_BY_FILENAME) if record is not None else None

    def _by_title_key(self, title: str, duration: float | None, tolerance: float) -> Mapping[str, Any] | None:
        key = title_key(title)
        if not key or duration is None:
            return None
        version = _version(title)
        variants = named_variants(title)
        same_title: dict[str, Mapping[str, Any]] = {}
        for song_id in dict.fromkeys(self._by_title.get(key, ())):
            record = self.records[song_id]
            if any(
                title_key(name) == key and _version(name) == version and named_variants(name) == variants
                for name in _record_names(record)
            ):
                same_title[song_id] = record
        matches = [
            record for record in same_title.values()
            if _duration_agrees(duration, _record_seconds(record), tolerance) is True
        ]
        if matches:
            return _pick(matches)
        # A cut-short file is accepted on title evidence only when the title
        # names a single recording at all, so no other version can be meant.
        trimmed = [
            record for record in same_title.values()
            if _trimmed_from(duration, _record_seconds(record), tolerance)
        ]
        return _pick(trimmed) if trimmed and len(trimmed) == len(same_title) else None


def load_catalogue_records(
    settings: Settings,
    *,
    page_fetcher: PageFetcher = search_songs,
    refresh: bool = True,
    progress: ProgressCallback | None = None,
) -> tuple[list[Mapping[str, Any]], int]:
    """Read every catalogue page. Returns the records and the request count.

    Raises when the very first page cannot be read; a later failure stops the
    walk and returns what was read so far (identification then simply finds
    fewer songs, never wrong ones).
    """

    records: list[Mapping[str, Any]] = []
    requests = 0
    page = 1
    pages = 0
    while page <= MAX_CATALOGUE_PAGES:
        if progress:
            progress("Reading catalogue page", page, pages or page)
        try:
            data = page_fetcher(settings, "", page=page, page_size=CATALOGUE_PAGE_SIZE, refresh=refresh)
        except Exception:
            if page == 1:
                raise
            break
        requests += 1
        if not isinstance(data, Mapping):
            break
        try:
            pages = max(1, math.ceil(int(data.get("count") or 0) / CATALOGUE_PAGE_SIZE))
        except (TypeError, ValueError):
            pages = page
        results = data.get("results") or ()
        records.extend(record for record in results if isinstance(record, Mapping))
        if not data.get("next") or not results:
            break
        page += 1
    return records, requests


IDENTITY_BY_SESSION_EDIT = "session edit"


def identify_session_edit(
    index: CatalogueIndex,
    path: Path,
    session_assets: Sequence[Any],
    eras: Mapping[str, str],
) -> CatalogueMatch | None:
    """Recognise a downloaded session edit by its hosted file name.

    Session edits live outside the song catalogue (``Session Edits/<era>/``).
    The file name must equal exactly one hosted session edit, and exactly one
    catalogue song must claim that file the same way Browse pairs songs with
    session media (title, version and era).
    """

    from .session_media import SessionAssetKind, SessionIndex, match_song

    key = filename_key(path.name)
    assets = [
        asset for asset in session_assets
        if getattr(asset, "kind", None) is SessionAssetKind.EDIT and filename_key(asset.name) == key
    ]
    if len(assets) != 1:
        return None
    asset = assets[0]
    single = SessionIndex((asset,))
    stem_key = title_key(asset.stem)
    owners: dict[str, Mapping[str, Any]] = {}
    for song_id, record in index.records.items():
        names = _record_names(record)
        if not any(title_key(name) == stem_key for name in names):
            continue
        era = record.get("era")
        era_name = str(era.get("name") or "") if isinstance(era, Mapping) else str(era or "")
        media = match_song(
            single,
            title=str(record.get("name") or ""),
            alternate_titles=names[1:],
            era=eras.get(era_name, era_name) or None,
        )
        if media.edits:
            owners[song_id] = record
    # The same song can be listed again as a recording-session entry without
    # lyrics; only entries that carry lyrics can be the source of an update.
    with_lyrics = [
        record for record in owners.values()
        if str(record.get("synced_lyrics") or "").strip() or str(record.get("lyrics") or "").strip()
    ]
    record = _pick(with_lyrics)
    return CatalogueMatch(record, IDENTITY_BY_SESSION_EDIT) if record is not None else None
