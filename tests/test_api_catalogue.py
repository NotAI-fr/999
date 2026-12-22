import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import juice_lyrics.api.client as client
from juice_lyrics.config.settings import Settings

FIXTURES = Path(__file__).parent / "fixtures" / "catalogue"


def _fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_song_request_uses_canonical_filters_page_and_page_size(tmp_path, monkeypatch):
    urls = []
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client, "api_get", lambda url, timeout: urls.append(url) or {"count": 0, "results": []})

    client.search_songs(
        Settings(cache_ttl_hours=0, delay=0),
        "Rental",
        category="unreleased",
        era="DRFL",
        page=2,
        page_size=50,
        refresh=True,
    )

    parsed = urlparse(urls[0])
    assert parsed.path == "/juicewrld/songs/"
    assert parse_qs(parsed.query) == {
        "search": ["Rental"],
        "category": ["unreleased"],
        "era": ["DRFL"],
        "page": ["2"],
        "page_size": ["50"],
    }


def test_filter_only_request_preserves_blank_search_and_server_filters(tmp_path, monkeypatch):
    urls = []
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client, "api_get", lambda url, timeout: urls.append(url) or {"count": 0, "results": []})

    client.search_songs(
        Settings(cache_ttl_hours=0, delay=0),
        "",
        category="unreleased",
        era="DRFL",
        refresh=True,
    )

    assert "search=" in urlparse(urls[0]).query
    assert "category=unreleased" in urls[0]
    assert "era=DRFL" in urls[0]


def test_case_sensitive_filter_values_have_distinct_cache_entries(tmp_path, monkeypatch):
    urls = []
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client, "api_get", lambda url, timeout: urls.append(url) or {"count": 0, "results": []})
    settings = Settings(cache_ttl_hours=24, delay=0)

    client.search_songs(settings, "", era="drfl")
    client.search_songs(settings, "", era="DRFL")

    assert len(urls) == 2
    assert len(list(tmp_path.glob("catalogue_v3_*.json"))) == 2


def test_api_metadata_shapes_and_era_pagination(tmp_path, monkeypatch):
    urls = []
    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)

    def api_get(url, timeout):
        urls.append(url)
        if "/categories/" in url:
            return _fixture("categories.json")
        if "page=1" in url:
            return _fixture("eras_page_1.json")
        return _fixture("eras_page_2.json")

    monkeypatch.setattr(client, "api_get", api_get)
    settings = Settings(cache_ttl_hours=0, delay=0)

    categories = client.get_categories(settings, refresh=True)
    eras = client.get_eras(settings, refresh=True)

    assert categories["categories"][1] == {"value": "unreleased", "label": "Unreleased"}
    assert [(era["id"], era["name"]) for era in eras] == [(109, "WOD"), (110, "DRFL"), (130, "DRFL (TV)")]
    assert len([url for url in urls if "/eras/" in url]) == 2


def test_expired_cache_is_used_when_the_api_is_unreachable(tmp_path, monkeypatch):
    import os
    import time as _time

    monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(client.time, "sleep", lambda seconds: None)
    settings = Settings(music_dir=tmp_path, delay=0)
    monkeypatch.setattr(client, "api_get", lambda url, timeout: {"count": 1, "results": [{"id": 1}]})
    assert client.search_songs(settings, "Rental")["count"] == 1

    for path in tmp_path.iterdir():
        old = _time.time() - 10 * 24 * 3600
        os.utime(path, (old, old))

    def offline(url, timeout):
        raise RuntimeError("Could not reach the Juice WRLD API: offline")

    monkeypatch.setattr(client, "api_get", offline)
    assert client.search_songs(settings, "Rental")["results"] == [{"id": 1}]


def test_api_get_retries_rate_limits_then_succeeds(monkeypatch):
    from urllib.error import HTTPError

    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"ok": true}'

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            raise HTTPError(request.full_url, 429, "Too Many Requests", {}, None)
        return Response()

    monkeypatch.setattr(client, "urlopen", fake_urlopen)
    monkeypatch.setattr(client.time, "sleep", lambda seconds: None)

    assert client.api_get("https://example.invalid/songs/", 5) == {"ok": True}
    assert len(calls) == 2


def test_api_get_does_not_retry_not_found(monkeypatch):
    from urllib.error import HTTPError

    calls = []

    def fake_urlopen(request, timeout):
        calls.append(1)
        raise HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(client, "urlopen", fake_urlopen)
    monkeypatch.setattr(client.time, "sleep", lambda seconds: None)

    try:
        client.api_get("https://example.invalid/songs/1/", 5)
    except RuntimeError as exc:
        assert "404" in str(exc)
    else:
        raise AssertionError("expected an error")
    assert calls == [1]


def test_connection_dropped_mid_answer_is_retried_then_uses_saved_copy(tmp_path, monkeypatch):
    from http.client import IncompleteRead

    for error in (ConnectionResetError("reset"), IncompleteRead(b"x")):
        attempts = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                attempts.append(1)
                raise error

        monkeypatch.setattr(client, "CACHE_DIR", tmp_path)
        monkeypatch.setattr(client, "urlopen", lambda *args, **kwargs: Response())
        monkeypatch.setattr(client.time, "sleep", lambda seconds: None)
        (tmp_path / "saved.json").write_text('{"saved": 1}', encoding="utf-8")

        result = client._cached_get(Settings(cache_ttl_hours=0), "https://example.invalid", "saved.json", False)

        assert result == {"saved": 1}
        assert len(attempts) == client.API_RETRIES + 1
