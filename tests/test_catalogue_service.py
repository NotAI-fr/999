import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from juice_lyrics.config.settings import Settings
from juice_lyrics.services.catalogue import (
    CatalogueFilterMetadata,
    CataloguePage,
    LyricAvailability,
    get_catalogue_filters,
    get_song_details,
    get_song_details_by_id,
    search_catalogue,
    search_catalogue_page,
)


def test_empty_catalogue_search_preserves_filters():
    calls = []

    def searcher(settings, query, **kwargs):
        calls.append((query, kwargs))
        return {"results": []}

    results = search_catalogue(
        Settings(),
        "rental",
        category="unreleased",
        era="DRFL",
        refresh=True,
        searcher=searcher,
    )

    assert results == ()
    assert calls == [("rental", {
        "category": "unreleased",
        "era": "DRFL",
        "page": 1,
        "page_size": 50,
        "refresh": True,
    })]


def test_catalogue_search_forwards_empty_title_with_server_filters():
    calls = []

    def searcher(settings, query, **kwargs):
        calls.append((query, kwargs))
        return {"results": []}

    results = search_catalogue(
        Settings(),
        "",
        category="unreleased",
        era="DRFL",
        searcher=searcher,
    )

    assert results == ()
    assert calls == [("", {
        "category": "unreleased",
        "era": "DRFL",
        "page": 1,
        "page_size": 50,
        "refresh": False,
    })]


def test_search_normalizes_shapes_lyrics_and_downloadability(tmp_path):
    records = [
        {
            "id": 1,
            "name": "Synced Song",
            "category": "unreleased",
            "era": "DRFL",
            "length": "3:00",
            "credited_artists": "Juice WRLD",
            "producers": [{"name": "Producer One"}, "Producer Two"],
            "path": "Tracks/Synced Song.mp3",
            "synced_lyrics": "[00:01.00] line",
            "lyrics": "line",
        },
        {
            "id": "2",
            "title": "Plain Song",
            "era": {"id": 4, "name": "JW3"},
            "artist": [{"name": "Juice WRLD"}],
            "producer": {"name": "Producer Three"},
            "download_url": "https://example.invalid/plain.mp3",
            "lyrics": "plain lyrics",
        },
        {"id": 3, "name": "Unavailable", "era": None},
    ]

    results = search_catalogue(
        Settings(music_dir=tmp_path),
        "song",
        searcher=lambda *args, **kwargs: {"results": records},
    )

    assert [result.selection_index for result in results] == [1, 2, 3]
    assert [result.title for result in results] == ["Synced Song", "Plain Song", "Unavailable"]
    assert results[0].era == "DRFL"
    assert results[1].era == "JW3"
    assert results[0].artists == ("Juice WRLD",)
    assert results[0].producers == ("Producer One", "Producer Two")
    assert results[1].producers == ("Producer Three",)
    assert results[0].lyrics is LyricAvailability.SYNCED
    assert results[1].lyrics is LyricAvailability.PLAIN
    assert results[2].lyrics is LyricAvailability.NONE
    assert results[0].downloadable is True
    assert results[1].downloadable is True
    assert results[2].downloadable is False


def test_page_normalizes_total_next_previous_and_visible_range(tmp_path):
    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "catalogue" / "songs_unreleased_drfl_page_2.json").read_text(encoding="utf-8")
    )
    calls = []

    page = search_catalogue_page(
        Settings(music_dir=tmp_path),
        "",
        category="unreleased",
        era="DRFL",
        page=2,
        page_size=50,
        searcher=lambda settings, query, **kwargs: calls.append((query, kwargs)) or payload,
    )

    assert isinstance(page, CataloguePage)
    assert page.total_count == 235
    assert page.page == 2
    assert page.page_size == 50
    assert page.previous_page == 1
    assert page.next_page == 3
    assert page.range_start == 51
    assert page.range_end == 52
    assert [result.song_id for result in page.results] == [95214, 95061]
    assert calls[0][1]["page"] == 2
    assert calls[0][1]["page_size"] == 50


def test_filter_metadata_maps_labels_to_canonical_request_values():
    metadata = get_catalogue_filters(
        Settings(),
        category_fetcher=lambda *args, **kwargs: json.loads(
            (Path(__file__).parent / "fixtures" / "catalogue" / "categories.json").read_text(encoding="utf-8")
        ),
        era_fetcher=lambda *args, **kwargs: json.loads(
            (Path(__file__).parent / "fixtures" / "catalogue" / "eras_page_1.json").read_text(encoding="utf-8")
        )["results"],
    )

    assert isinstance(metadata, CatalogueFilterMetadata)
    assert [(item.label, item.value) for item in metadata.categories] == [
        ("Released", "released"),
        ("Unreleased", "unreleased"),
        ("Unsurfaced", "unsurfaced"),
        ("Recording Session", "recording_session"),
    ]
    drfl = next(item for item in metadata.eras if item.label == "DRFL")
    assert drfl.value == "DRFL"
    assert drfl.identifier == 110


def test_details_by_id_uses_stable_selected_song_id(tmp_path):
    fetched = []
    details = get_song_details_by_id(
        Settings(music_dir=tmp_path),
        95214,
        selection_index=7,
        details_fetcher=lambda settings, song_id: fetched.append(song_id) or {
            "id": song_id,
            "name": "Rental (v1)",
            "era": {"id": 110, "name": "DRFL"},
            "category": "unreleased",
        },
    )

    assert details is not None
    assert details.song_id == 95214
    assert details.selection_index == 7
    assert fetched == [95214]


def test_details_normalize_explicit_track_number_and_released_path_album(tmp_path):
    details = get_song_details_by_id(
        Settings(music_dir=tmp_path),
        94102,
        details_fetcher=lambda settings, song_id: {
            "id": song_id,
            "name": "10 Feet",
            "category": "released",
            "track_number": "8/22",
            "path": "Compilation/Released Discography/11. Death Race For Love/10 Feet.mp3",
        },
    )

    assert details is not None
    assert details.album == "Death Race For Love"
    assert details.track_number == "8/22"


def test_search_handles_malformed_optional_metadata_without_writes(tmp_path):
    settings = Settings(music_dir=tmp_path / "does-not-exist")
    record = {
        "id": True,
        "name": {"unexpected": "shape"},
        "era": {"unexpected": "shape"},
        "length": ["3:00"],
        "credited_artists": [{"unexpected": "shape"}, None],
        "producers": 42,
        "album": 42,
    }

    result = search_catalogue(
        settings,
        "bad",
        searcher=lambda *args, **kwargs: {"results": [record]},
    )[0]

    assert result.song_id is None
    assert result.title is None
    assert result.era is None
    assert result.length is None
    assert result.artists == ()
    assert result.producers == ()
    assert result.album is None
    assert result.media_path is None
    assert result.downloadable is False
    assert not settings.music_dir.exists()


def test_details_selects_index_fetches_and_normalizes_content(tmp_path):
    search_records = [
        {"id": 10, "name": "First"},
        {"id": 20, "name": "Second"},
    ]
    fetched_ids = []

    def fetcher(settings, song_id):
        fetched_ids.append(song_id)
        return {
            "id": song_id,
            "name": "Second Details",
            "category": "unreleased",
            "era": {"name": "WOD"},
            "length": "2:19",
            "credited_artists": ["Juice WRLD", {"name": "Guest"}],
            "producers": "Producer",
            "path": "Tracks/Second.mp3",
            "synced_lyrics": "[00:01.00] synced",
            "lyrics": "plain fallback",
        }

    details = get_song_details(
        Settings(music_dir=tmp_path),
        "second",
        selection_index=2,
        refresh=True,
        searcher=lambda settings, query, refresh=False: search_records,
        details_fetcher=fetcher,
    )

    assert details is not None
    assert details.selection_index == 2
    assert details.song_id == 20
    assert details.title == "Second Details"
    assert details.era == "WOD"
    assert details.artists == ("Juice WRLD", "Guest")
    assert details.producers == ("Producer",)
    assert details.lyrics is LyricAvailability.SYNCED
    assert details.synced_lyrics == "[00:01.00] synced"
    assert details.plain_lyrics == "plain fallback"
    assert details.downloadable is True
    assert fetched_ids == [20]


def test_details_empty_invalid_index_and_fetch_fallback(tmp_path):
    settings = Settings(music_dir=tmp_path)
    assert get_song_details(
        settings,
        "none",
        searcher=lambda *args, **kwargs: [],
    ) is None

    searcher = lambda *args, **kwargs: [{"id": 1, "name": "Fallback", "lyrics": "plain"}]
    with pytest.raises(RuntimeError, match="--index is outside the result list"):
        get_song_details(settings, "song", selection_index=2, searcher=searcher)

    details = get_song_details(
        settings,
        "song",
        searcher=searcher,
        details_fetcher=lambda *args: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    assert details is not None
    assert details.title == "Fallback"
    assert details.lyrics is LyricAvailability.PLAIN


def test_facts_drop_the_headings_and_line_breaks_of_the_site(tmp_path):
    record = {
        "id": 7,
        "name": "Facts",
        "record_dates": "Recorded\r\nMarch 2, 2018.\nFile Exported\nMarch 4, 2018.",
        "recording_locations": "Guest's Vocals\nExample Studio, Chicago, IL.",
        "date_leaked": "January 25, 2026",
        "release_date": "Released\nMay 5, 2020.",
        "leak_type": "Demo Track\n(Complete)",
        "bpm": "136",
        "key": "A minor",
        "key_source": "analysis",
        "instrumentals": "N/A",
        "additional_information": "Two sentences. Both stay.",
        "engineers": None,
    }
    result = get_song_details_by_id(Settings(music_dir=tmp_path), 7, details_fetcher=lambda *args: record)
    assert result.facts == (
        ("Recorded", "March 2, 2018\nFile Exported: March 4, 2018"),
        ("Studio", "Guest's Vocals: Example Studio, Chicago, IL"),
        ("Surfaced", "January 25, 2026"),
        ("Released", "May 5, 2020"),
        ("Version", "Demo Track (Complete)"),
        ("Tempo", "136 BPM, A minor (estimated)"),
        ("Notes", "Two sentences. Both stay."),
    )
