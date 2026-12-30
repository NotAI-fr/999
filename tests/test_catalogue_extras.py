"""Alternate titles, lyric search, catalogue stats and on-demand cover art."""

import asyncio
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest
from rich.console import Group
from textual.widgets import Input, Select

import juice_lyrics.api.client as client
from juice_lyrics.config.settings import Settings
from juice_lyrics.services import LibraryStatus, QueueSnapshot
from juice_lyrics.services.catalogue import (
    CatalogueFilterMetadata,
    CatalogueSearchResult,
    CatalogueStatGroup,
    CatalogueStats,
    LyricAvailability,
    find_lyric_match,
    get_catalogue_stats,
    matched_alternate_title,
    search_catalogue_page,
)
from juice_lyrics.tui import JuiceLyricsApp
from juice_lyrics.tui.screens.cover import CoverArtDialog, render_cover
from juice_lyrics.tui.screens.dashboard import catalogue_text, meter

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2"
    "21bc330000000049454e44ae426082"
)


def _record(**changes):
    record = {
        "id": 7,
        "name": "Real Title",
        "category": "unreleased",
        "era": {"name": "DRFL"},
        "path": "Tracks/Real Title.mp3",
        "track_titles": ["Real Title", "Other Name", "other name", "Third Name"],
        "lyrics": "First line here\nI remember this lyric\nLast line",
    }
    record.update(changes)
    return record


# --- service ---------------------------------------------------------------


def test_alternate_titles_drop_main_title_and_repeats():
    page = search_catalogue_page(
        Settings(), "other", searcher=lambda *args, **kwargs: {"results": [_record()]}
    )
    assert page.results[0].alternate_titles == ("Other Name", "Third Name")


def test_alternate_titles_accept_a_delimited_string():
    page = search_catalogue_page(
        Settings(),
        "x",
        searcher=lambda *args, **kwargs: {"results": [_record(track_titles="Real Title; Alt One\nAlt Two")]},
    )
    assert page.results[0].alternate_titles == ("Alt One", "Alt Two")


def test_matched_alternate_title_only_when_main_title_does_not_match():
    page = search_catalogue_page(
        Settings(), "x", searcher=lambda *args, **kwargs: {"results": [_record()]}
    )
    result = page.results[0]
    assert matched_alternate_title(result, "third") == "Third Name"
    assert matched_alternate_title(result, "real") is None
    assert matched_alternate_title(result, "nothing") is None


def test_lyric_search_forwards_flag_and_reports_matching_line():
    calls = []

    def searcher(settings, query, **kwargs):
        calls.append(kwargs)
        return {"results": [_record()]}

    page = search_catalogue_page(Settings(), "remember THIS", lyrics=True, searcher=searcher)
    assert calls[0]["lyrics"] is True
    assert page.results[0].lyric_match == "I remember this lyric"

    search_catalogue_page(Settings(), "title", searcher=searcher)
    assert "lyrics" not in calls[1]


def test_lyric_match_strips_lrc_timestamps():
    record = {"lyrics": None, "synced_lyrics": "[00:01.00]Hello there\n[00:03.50][00:09.00]Shine on me"}
    assert find_lyric_match(record, "shine on") == "Shine on me"
    assert find_lyric_match(record, "missing words") is None


def test_catalogue_stats_normalize_common_shapes():
    def fetcher(settings, *, refresh):
        return {
            "total_songs": 2000,
            "category_stats": {"released": 300, "unreleased": {"count": 1500}, "unsurfaced": 200},
            "eras": [{"name": "DRFL", "count": 400}, {"name": "JW3", "song_count": 10}],
            "total_play_count": 99,
            "label": "ignored text",
        }

    stats = get_catalogue_stats(Settings(), fetcher=fetcher)
    assert stats.total_songs == 2000
    assert stats.figures == (("Total play count", 99),)
    assert stats.groups[0] == CatalogueStatGroup(
        "Category stats", (("Unreleased", 1500), ("Released", 300), ("Unsurfaced", 200))
    )
    assert stats.groups[1].counts == (("DRFL", 400), ("JW3", 10))


def test_catalogue_text_and_meter():
    assert meter(0, 0, 4) == "░░░░"
    assert meter(3, 4, 4) == "███░"
    stats = CatalogueStats(10, (CatalogueStatGroup("Categories", (("Released", 5),)),))
    rendered = catalogue_text(stats).plain
    assert "Songs 10" in rendered
    assert "Released" in rendered
    assert "No catalogue counts" in catalogue_text(CatalogueStats(None, ())).plain


# --- API client ------------------------------------------------------------


def test_lyric_search_uses_the_lyrics_parameter(tmp_path, monkeypatch):
    urls = []
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client, "api_get", lambda url, timeout: urls.append(url) or {"results": []})
    settings = Settings(cache_ttl_hours=0, delay=0)

    client.search_songs(settings, "lucid dreams", lyrics=True, refresh=True)
    client.search_songs(settings, "lucid dreams", refresh=True)

    assert parse_qs(urlparse(urls[0]).query)["lyrics"] == ["lucid dreams"]
    assert "search" not in parse_qs(urlparse(urls[0]).query)
    assert parse_qs(urlparse(urls[1]).query)["search"] == ["lucid dreams"]
    # Different modes never share a cache entry.
    assert len(list(tmp_path.glob("catalogue_v3_*.json"))) == 2


def test_stats_are_cached(tmp_path, monkeypatch):
    urls = []
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client, "api_get", lambda url, timeout: urls.append(url) or {"total_songs": 1})
    settings = Settings(cache_ttl_hours=1, delay=0)
    assert client.get_stats(settings) == {"total_songs": 1}
    assert client.get_stats(settings) == {"total_songs": 1}
    assert len(urls) == 1 and urls[0].endswith("/stats/")


class _Response:
    def __init__(self, body):
        self.body = body

    def read(self, limit=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_cover_art_downloads_once_and_reuses_cache(tmp_path, monkeypatch):
    requests = []
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client, "urlopen", lambda request, timeout: requests.append(request.full_url) or _Response(PNG_1X1))
    settings = Settings()

    first = client.get_cover_art(settings, "Tracks/Song A.mp3")
    second = client.get_cover_art(settings, "Tracks/Song A.mp3")

    assert first == second and first.suffix == ".png"
    assert first.read_bytes() == PNG_1X1
    assert len(requests) == 1
    assert "/files/cover-art/?path=Tracks/Song%20A.mp3" in requests[0]
    assert not list(tmp_path.rglob("*.part"))


def test_cover_art_rejects_non_image_responses(tmp_path, monkeypatch):
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client, "urlopen", lambda request, timeout: _Response(b'{"error": "no cover"}'))
    with pytest.raises(RuntimeError, match="No cover art"):
        client.get_cover_art(Settings(), "Tracks/Song.mp3")
    assert not list((tmp_path / "cover-art").glob("*")) if (tmp_path / "cover-art").exists() else True


def test_render_cover_is_optional(tmp_path):
    image = tmp_path / "cover.png"
    image.write_bytes(PNG_1X1)
    try:
        import PIL  # noqa: F401
    except ImportError:
        assert render_cover(image, 10, 5) is None
    else:
        rendered = render_cover(image, 10, 5)
        assert rendered is not None and "▀" in rendered.plain


# --- TUI -------------------------------------------------------------------


def _result(**changes):
    values = dict(
        selection_index=1,
        song_id=1,
        title="Real Title",
        category="unreleased",
        era="DRFL",
        length="3:00",
        artists=("Juice WRLD",),
        producers=(),
        media_path="Tracks/Real Title.mp3",
        lyrics=LyricAvailability.SYNCED,
        downloadable=True,
        alternate_titles=("Other Name",),
    )
    values.update(changes)
    return CatalogueSearchResult(**values)


def _app(tmp_path, *, search, stats=None, cover=None):
    return JuiceLyricsApp(
        Settings(music_dir=tmp_path / "music"),
        library_status_provider=lambda settings: LibraryStatus(tmp_path / "music", 4, 2, 1, 1, 0, 0, 0),
        queue_snapshot_provider=lambda: QueueSnapshot((), 0, 0, 0, 0, 0),
        catalogue_search_provider=search,
        catalogue_details_provider=lambda *args, **kwargs: None,
        catalogue_filters_provider=lambda *args, **kwargs: CatalogueFilterMetadata((), ()),
        catalogue_stats_provider=stats,
        cover_art_provider=cover,
    )


def _text(app, selector):
    widget = app.query_one(selector)
    if isinstance(getattr(widget, "renderable", None), Group):
        return "\n".join(str(part) for part in widget.renderable.renderables)
    return str(widget.render())


async def _search(app, pilot, query):
    await pilot.press("2")
    await pilot.pause()
    field = app.query_one("#browse-query", Input)
    field.value = query
    field.focus()
    await pilot.press("enter")
    await pilot.pause()
    await app.screen._search_worker.wait()
    await pilot.pause()


def test_browse_shows_the_alternate_title_that_matched(tmp_path):
    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (_result(),))
        async with app.run_test(size=(200, 40)) as pilot:
            await _search(app, pilot, "other")
            assert "Real Title (aka Other Name)" in _text(app, "#browse-results")
            assert "Also called Other Name" in _text(app, "#browse-details")

            await _search(app, pilot, "real")
            assert "(aka" not in _text(app, "#browse-results")

    asyncio.run(scenario())


def test_browse_lyric_mode_forwards_flag_and_shows_match(tmp_path):
    calls = []

    def search(settings, query, **kwargs):
        calls.append((query, kwargs))
        return (_result(lyric_match="I remember this lyric"),)

    async def scenario():
        app = _app(tmp_path, search=search)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.press("2")
            await pilot.pause()
            app.query_one("#browse-mode", Select).value = "lyrics"
            await pilot.pause()
            assert calls == []
            assert app.query_one("#browse-query", Input).placeholder == "A lyric line you remember"
            await _search(app, pilot, "remember this")
            assert calls[-1] == ("remember this", {
                "category": None, "era": None, "page": 1, "page_size": 50, "refresh": False, "lyrics": True,
            })
            details = _text(app, "#browse-details")
            assert "I remember this lyric" in details
            assert "(aka" not in _text(app, "#browse-results")

            await pilot.press("r")
            await app.screen._search_worker.wait()
            assert calls[-1][1]["lyrics"] is True and calls[-1][1]["refresh"] is True

    asyncio.run(scenario())


def test_cover_art_is_fetched_only_on_request(tmp_path):
    image = tmp_path / "cover.png"
    image.write_bytes(PNG_1X1)
    fetched = []

    async def scenario():
        app = _app(
            tmp_path,
            search=lambda *args, **kwargs: (_result(),),
            cover=lambda settings, path: fetched.append(path) or image,
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await _search(app, pilot, "real")
            assert fetched == []
            await pilot.press("enter", "c")
            await pilot.pause()
            dialog = app.screen
            assert isinstance(dialog, CoverArtDialog)
            await dialog._worker.wait()
            await pilot.pause()
            assert fetched == ["Tracks/Real Title.mp3"]
            assert dialog.outcome.path == image
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen.id == "screen-browse"

    asyncio.run(scenario())


def test_cover_art_failure_is_reported_in_the_dialog(tmp_path):
    def missing(settings, path):
        raise RuntimeError("No cover art is embedded in this song")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (_result(),), cover=missing)
        async with app.run_test(size=(120, 40)) as pilot:
            await _search(app, pilot, "real")
            await pilot.press("enter", "c")
            await pilot.pause()
            await app.screen._worker.wait()
            await pilot.pause()
            assert "No cover art is embedded" in _text(app, "#cover-status")

    asyncio.run(scenario())


def test_dashboard_shows_catalogue_counts_and_lyric_coverage(tmp_path):
    calls = []

    def stats(settings, *, refresh):
        calls.append(refresh)
        return CatalogueStats(2000, (CatalogueStatGroup("Categories", (("Unreleased", 1500),)),))

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (), stats=stats)
        async with app.run_test(size=(140, 45)) as pilot:
            await app.screen._stats_worker.wait()
            await pilot.pause()
            catalogue = _text(app, "#catalogue-data")
            assert "Songs 2,000" in catalogue
            assert "Unreleased" in catalogue
            assert "Lyrics coverage" in _text(app, "#library-data")
            assert "75%" in _text(app, "#library-data")
            assert "Browse" in _text(app, "#dashboard-actions")
            assert calls == [False]

            await pilot.press("2", "1")
            await pilot.pause()
            assert calls == [False]
            await pilot.press("r")
            await app.screen._stats_worker.wait()
            assert calls == [False, True]

    asyncio.run(scenario())


def test_dashboard_catalogue_failure_does_not_hide_library(tmp_path):
    def stats(settings, *, refresh):
        raise RuntimeError("Could not reach the Juice WRLD API")

    async def scenario():
        app = _app(tmp_path, search=lambda *args, **kwargs: (), stats=stats)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.screen._stats_worker.wait()
            await app.screen._refresh_worker.wait()
            await pilot.pause()
            assert "Catalogue counts unavailable" in _text(app, "#catalogue-data")
            assert "Could not reach" in _text(app, "#catalogue-error")
            assert "Audio tracks         4" in _text(app, "#library-data")

    asyncio.run(scenario())
