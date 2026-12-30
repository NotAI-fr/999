from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import re
from typing import Any

from ..acquisition.resolver import ResourceResolutionError, resolve_resource
from ..api.client import (
    get_categories,
    get_eras,
    get_song,
    get_stats,
    search_song_names,
    search_songs,
)
from ..config.settings import Settings

SearchResponse = Mapping[str, Any]
SearchFunction = Callable[..., SearchResponse]
NameSearchFunction = Callable[..., Sequence[Any]]
DetailsFunction = Callable[[Settings, int], Mapping[str, Any]]
CategoryFunction = Callable[..., Mapping[str, Any]]
EraFunction = Callable[..., Sequence[Mapping[str, Any]]]
SongId = int | str


class LyricAvailability(str, Enum):
    SYNCED = "synced"
    PLAIN = "plain"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class CatalogueSearchResult:
    selection_index: int
    song_id: SongId | None
    title: str | None
    category: str | None
    era: str | None
    length: str | None
    artists: tuple[str, ...]
    producers: tuple[str, ...]
    media_path: str | None
    lyrics: LyricAvailability
    downloadable: bool
    album: str | None = None
    track_number: str | None = None
    alternate_titles: tuple[str, ...] = ()
    lyric_match: str | None = None
    facts: tuple[tuple[str, str], ...] = ()
    # The site's own entry for the recording session; see recording_sessions.py.
    recording: CatalogueSearchResult | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class CataloguePage:
    results: tuple[CatalogueSearchResult, ...]
    page: int
    page_size: int
    total_count: int
    next_page: int | None
    previous_page: int | None

    @property
    def range_start(self) -> int:
        return (self.page - 1) * self.page_size + 1 if self.results else 0

    @property
    def range_end(self) -> int:
        return self.range_start + len(self.results) - 1 if self.results else 0


@dataclass(frozen=True, slots=True)
class CatalogueFilterOption:
    label: str
    value: str
    identifier: int | str | None = None


@dataclass(frozen=True, slots=True)
class CatalogueFilterMetadata:
    categories: tuple[CatalogueFilterOption, ...]
    eras: tuple[CatalogueFilterOption, ...]


@dataclass(frozen=True, slots=True)
class SongDetails:
    selection_index: int
    song_id: SongId | None
    title: str | None
    category: str | None
    era: str | None
    length: str | None
    artists: tuple[str, ...]
    producers: tuple[str, ...]
    media_path: str | None
    lyrics: LyricAvailability
    synced_lyrics: str | None
    plain_lyrics: str | None
    downloadable: bool
    album: str | None = None
    track_number: str | None = None
    alternate_titles: tuple[str, ...] = ()
    facts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogueStatGroup:
    label: str
    counts: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class CatalogueStats:
    total_songs: int | None
    groups: tuple[CatalogueStatGroup, ...]
    figures: tuple[tuple[str, int], ...] = ()


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return None
    text = str(value).strip()
    return text or None


def _named_values(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, Mapping):
        for key in ("name", "title"):
            text = _text(value.get(key))
            if text:
                return (text,)
        return ()
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        values: list[str] = []
        for item in value:
            values.extend(_named_values(item))
        return tuple(values)
    return ()


def _era(value: Any) -> str | None:
    if isinstance(value, Mapping):
        return _text(value.get("name"))
    return _text(value)


def _named_value(value: Any) -> str | None:
    if isinstance(value, Mapping):
        return _text(value.get("name")) or _text(value.get("title"))
    if isinstance(value, str):
        return _text(value)
    values = _named_values(value)
    return values[0] if values else None


def _catalogue_album(record: Mapping[str, Any]) -> str | None:
    explicit = _named_value(record.get("album"))
    if explicit:
        return explicit
    media_path = _text(record.get("path") or record.get("file_path"))
    category = _text(record.get("category"))
    if not media_path or category is None or category.casefold() != "released":
        return None
    parent = Path(media_path).parent.name.strip()
    parent = re.sub(r"^\d+\.\s*", "", parent).strip()
    if parent.casefold() in {"released", "released discography", "singles", "compilation"}:
        return None
    return parent or None


def _track_number(record: Mapping[str, Any]) -> str | None:
    for key in ("track_number", "track", "track_no"):
        value = record.get(key)
        if isinstance(value, bool) or isinstance(value, Mapping):
            continue
        if isinstance(value, (list, tuple)) and value:
            if (
                len(value) > 1
                and isinstance(value[0], int)
                and isinstance(value[1], int)
                and value[0] > 0
            ):
                value = f"{value[0]}/{value[1]}" if value[1] > 0 else value[0]
            else:
                value = value[0]
        text = _text(value)
        if text:
            return text
    return None


def _song_id(value: Any) -> SongId | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    return _text(value)


def _lyrics(record: Mapping[str, Any]) -> tuple[LyricAvailability, str | None, str | None]:
    synced = _text(record.get("synced_lyrics"))
    plain = _text(record.get("lyrics"))
    if synced:
        return LyricAvailability.SYNCED, synced, plain
    if plain:
        return LyricAvailability.PLAIN, None, plain
    return LyricAvailability.NONE, None, None


def _is_downloadable(settings: Settings, record: Mapping[str, Any]) -> bool:
    try:
        resolve_resource(
            dict(record),
            destination_dir=Path(settings.music_dir),
            api_base=settings.api_base,
        )
    except (ResourceResolutionError, TypeError, ValueError):
        return False
    return True


def _alternate_titles(record: Mapping[str, Any], title: str | None) -> tuple[str, ...]:
    """Return the API's other titles for a song, without the main title or repeats."""

    raw = record.get("track_titles")
    if isinstance(raw, str):
        raw = re.split(r"[\n;]", raw)
    seen = {title.casefold()} if title else set()
    titles: list[str] = []
    for value in _named_values(raw):
        text = value.strip()
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            titles.append(text)
    return tuple(titles)


_LRC_TIMESTAMP = re.compile(r"^\s*(?:\[[0-9:.]+\]\s*)+")
_WORDS = re.compile(r"[^\w']+")


def _lyric_words(text: str) -> str:
    return " ".join(_WORDS.sub(" ", text.casefold()).split())


def find_lyric_match(record: Mapping[str, Any], query: str) -> str | None:
    """Return the first lyric line that contains the searched words, if any."""

    needle = _lyric_words(query)
    if not needle:
        return None
    for key in ("lyrics", "synced_lyrics"):
        text = _text(record.get(key))
        if not text:
            continue
        for line in text.splitlines():
            clean = _LRC_TIMESTAMP.sub("", line).strip()
            if clean and needle in _lyric_words(clean):
                return clean
    return None


# What the site knows about how a song was made and came out: our label, its
# field, and the heading the site repeats inside the text.
_FACTS = (
    ("Recorded", "record_dates", "recorded"),
    ("Studio", "recording_locations", ""),
    ("Previewed", "preview_date", "first previewed"),
    ("Surfaced", "date_leaked", "surfaced"),
    ("Released", "release_date", "released"),
    ("Version", "leak_type", ""),
    ("Tempo", "", ""),
    ("Engineers", "engineers", ""),
    ("Session name", "session_titles", ""),
    ("Vocal takes", "session_tracking", "total vocal takes"),
    ("Notes", "additional_information", ""),
    ("Instrumental", "instrumentals", ""),
    ("Originals", "bitrate", ""),
    ("File names", "file_names", "file name:"),
)


def _facts(record: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    facts = []
    for label, key, heading in _FACTS:
        value = _fact_text(label, record.get(key), heading) if key else _tempo(record)
        if value:
            facts.append((label, value))
    return tuple(facts)


def _fact_text(label: str, value: Any, heading: str) -> str:
    """One line per entry, without the headings and full stops the site adds."""

    if not isinstance(value, str):
        return ""
    entries: list[str] = []
    lead = ""
    for line in value.splitlines():
        line = line.strip()
        if heading and line.casefold().startswith(heading):
            line = line[len(heading):].lstrip(": ")
        if not line or line.casefold() == "n/a":
            continue
        if label != "Notes":
            line = line.removesuffix(".")
        # "First Verse" on a line of its own says what the date or place below is for.
        if label in ("Recorded", "Studio") and "," not in line and not any(char.isdigit() for char in line):
            lead = f"{lead} {line.rstrip(':')}".strip()
            continue
        entries.append(f"{lead}: {line}" if lead else line)
        lead = ""
    if lead:
        entries.append(lead)
    return (" " if label == "Version" else "\n").join(entries)


def _tempo(record: Mapping[str, Any]) -> str:
    bpm = str(record.get("bpm") or "").strip()
    parts = [f"{bpm} BPM" if bpm else "", _text(record.get("key")) or ""]
    text = ", ".join(filter(None, parts))
    if text and "analysis" in (record.get("bpm_source"), record.get("key_source")):
        text += " (estimated)"
    return text


def _common_fields(settings: Settings, record: Mapping[str, Any]) -> dict[str, Any]:
    lyric_status, synced, plain = _lyrics(record)
    title = _text(record.get("title")) or _text(record.get("name"))
    return {
        "song_id": _song_id(record.get("id")),
        "title": title,
        "alternate_titles": _alternate_titles(record, title),
        "category": _text(record.get("category")),
        "era": _era(record.get("era")),
        "length": _text(record.get("length")),
        "artists": _named_values(record.get("credited_artists") or record.get("artist")),
        "producers": _named_values(record.get("producers") or record.get("producer")),
        "media_path": _text(record.get("path") or record.get("file_path")),
        "lyrics": lyric_status,
        "synced_lyrics": synced,
        "plain_lyrics": plain,
        "downloadable": _is_downloadable(settings, record),
        "album": _catalogue_album(record),
        "track_number": _track_number(record),
        "facts": _facts(record),
    }


def search_catalogue(
    settings: Settings,
    query: str,
    *,
    category: str | None = None,
    era: str | None = None,
    refresh: bool = False,
    lyrics: bool = False,
    searcher: SearchFunction = search_songs,
) -> tuple[CatalogueSearchResult, ...]:
    """Search and normalize catalogue records without changing application state."""

    return search_catalogue_page(
        settings,
        query,
        category=category,
        era=era,
        refresh=refresh,
        lyrics=lyrics,
        searcher=searcher,
    ).results


def search_catalogue_page(
    settings: Settings,
    query: str,
    *,
    category: str | None = None,
    era: str | None = None,
    page: int = 1,
    page_size: int = 50,
    refresh: bool = False,
    lyrics: bool = False,
    searcher: SearchFunction = search_songs,
) -> CataloguePage:
    """Return one normalized, server-filtered catalogue page.

    With ``lyrics=True`` the query is matched against lyric text instead of
    titles, and each result carries the first matching lyric line.
    """

    options: dict[str, Any] = {
        "category": category,
        "era": era,
        "page": page,
        "page_size": page_size,
        "refresh": refresh,
    }
    if lyrics:
        options["lyrics"] = True
    response = searcher(settings, query, **options)
    response_data = response if isinstance(response, Mapping) else {}
    raw_results = response_data.get("results", [])
    if not isinstance(raw_results, Sequence) or isinstance(raw_results, (str, bytes, bytearray)):
        raw_results = ()

    results: list[CatalogueSearchResult] = []
    for index, record in enumerate(raw_results, start=1):
        if not isinstance(record, Mapping):
            continue
        fields = _common_fields(settings, record)
        fields.pop("synced_lyrics")
        fields.pop("plain_lyrics")
        if lyrics:
            fields["lyric_match"] = find_lyric_match(record, query)
        results.append(CatalogueSearchResult(selection_index=index, **fields))
    normalized = tuple(results)
    total = _nonnegative_int(response_data.get("count"), len(normalized))
    return CataloguePage(
        results=normalized,
        page=max(1, page),
        page_size=max(1, page_size),
        total_count=total,
        next_page=page + 1 if response_data.get("next") else None,
        previous_page=page - 1 if page > 1 and response_data.get("previous") else None,
    )


def get_catalogue_filters(
    settings: Settings,
    *,
    refresh: bool = False,
    category_fetcher: CategoryFunction = get_categories,
    era_fetcher: EraFunction = get_eras,
) -> CatalogueFilterMetadata:
    """Normalize API-provided selector labels and canonical request values."""

    category_data = category_fetcher(settings, refresh=refresh)
    raw_categories = category_data.get("categories", []) if isinstance(category_data, Mapping) else []
    categories: list[CatalogueFilterOption] = []
    if isinstance(raw_categories, Sequence) and not isinstance(raw_categories, (str, bytes, bytearray)):
        for item in raw_categories:
            if not isinstance(item, Mapping):
                continue
            value = _text(item.get("value"))
            label = _text(item.get("label"))
            if value and label:
                categories.append(CatalogueFilterOption(label, value))

    eras: list[CatalogueFilterOption] = []
    for item in era_fetcher(settings, refresh=refresh):
        if not isinstance(item, Mapping):
            continue
        name = _text(item.get("name"))
        identifier = _song_id(item.get("id"))
        if name:
            eras.append(CatalogueFilterOption(name, name, identifier))
    return CatalogueFilterMetadata(tuple(categories), tuple(eras))


def get_song_details_by_id(
    settings: Settings,
    song_id: SongId,
    *,
    selection_index: int = 1,
    details_fetcher: DetailsFunction = get_song,
) -> SongDetails | None:
    """Load stable details for a selected catalogue record by numeric API ID."""

    try:
        numeric_id = int(song_id)
        record = details_fetcher(settings, numeric_id)
    except (TypeError, ValueError):
        return None
    if not isinstance(record, Mapping):
        return None
    return SongDetails(selection_index=selection_index, **_common_fields(settings, record))


def _nonnegative_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, parsed)


def get_song_details(
    settings: Settings,
    query: str,
    *,
    selection_index: int | None = None,
    refresh: bool = False,
    searcher: NameSearchFunction = search_song_names,
    details_fetcher: DetailsFunction = get_song,
) -> SongDetails | None:
    """Select a search result and return normalized song details."""

    raw_results = searcher(settings, query, refresh=refresh)
    results = list(raw_results) if isinstance(raw_results, Sequence) else []
    if not results:
        return None

    selected = selection_index or 1
    if selected < 1 or selected > len(results):
        raise RuntimeError("--index is outside the result list")
    candidate = results[selected - 1]
    if not isinstance(candidate, Mapping):
        return None

    record: Mapping[str, Any] = candidate
    candidate_id = _song_id(candidate.get("id"))
    if candidate_id is not None:
        try:
            numeric_id = int(candidate_id)
            fetched = details_fetcher(settings, numeric_id)
            if isinstance(fetched, Mapping):
                record = fetched
        except Exception:
            pass

    fields = _common_fields(settings, record)
    return SongDetails(selection_index=selected, **fields)


def matched_alternate_title(result: CatalogueSearchResult | SongDetails, query: str) -> str | None:
    """Name the alternate title a title search matched when the main title does not."""

    needle = _lyric_words(query)
    if not needle or not result.alternate_titles:
        return None
    if needle in _lyric_words(result.title or ""):
        return None
    for alternate in result.alternate_titles:
        if needle in _lyric_words(alternate):
            return alternate
    return None


def _stat_label(key: str) -> str:
    text = re.sub(r"_+", " ", str(key)).strip()
    return text[:1].upper() + text[1:] if text else "Other"


def _stat_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and value.is_integer():
        return max(0, int(value))
    if isinstance(value, Mapping):
        for key in ("count", "total", "songs", "song_count"):
            if key in value:
                return _stat_count(value[key])
    return None


def _stat_name(item: Mapping[str, Any]) -> str | None:
    for key in ("label", "name", "category", "era", "title", "value"):
        text = _text(item.get(key))
        if text:
            return text
    return None


def _stat_group(label: str, value: Any) -> CatalogueStatGroup | None:
    counts: list[tuple[str, int]] = []
    if isinstance(value, Mapping):
        for key, raw in value.items():
            count = _stat_count(raw)
            if count is not None:
                name = _stat_name(raw) if isinstance(raw, Mapping) else None
                counts.append((name or _stat_label(key), count))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in value:
            if isinstance(item, Mapping):
                name = _stat_name(item)
                count = _stat_count(item)
                if name and count is not None:
                    counts.append((name, count))
    if not counts:
        return None
    counts.sort(key=lambda pair: (-pair[1], pair[0].casefold()))
    return CatalogueStatGroup(_stat_label(label), tuple(counts))


_TOTAL_KEYS = ("total_songs", "song_count", "songs", "total", "count")


def get_catalogue_stats(
    settings: Settings,
    *,
    refresh: bool = False,
    fetcher: Callable[..., Mapping[str, Any]] = get_stats,
) -> CatalogueStats:
    """Normalize ``/stats/`` without assuming more of its shape than needed."""

    data = fetcher(settings, refresh=refresh)
    if not isinstance(data, Mapping):
        return CatalogueStats(None, ())
    total: int | None = None
    figures: list[tuple[str, int]] = []
    groups: list[CatalogueStatGroup] = []
    for key, value in data.items():
        count = _stat_count(value) if not isinstance(value, Mapping) else None
        if count is not None:
            if total is None and str(key).casefold() in _TOTAL_KEYS:
                total = count
            else:
                figures.append((_stat_label(key), count))
            continue
        group = _stat_group(str(key), value)
        if group is not None:
            groups.append(group)
    return CatalogueStats(total, tuple(groups), tuple(figures))
