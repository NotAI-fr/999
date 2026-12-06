from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .. import __version__
from ..config.settings import CACHE_DIR, Settings


def ensure_cache() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


def cache_key(value: str) -> str:
    import re
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", value.lower()).strip("_") or "empty"


def build_download_url(api_base: str, path: str) -> str:
    path_str = str(path).strip()
    if path_str.startswith(("http://", "https://")):
        return path_str
    return f"{api_base.rstrip('/')}/files/download/?path={quote(path_str)}"


RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
API_RETRIES = 2
API_RETRY_DELAY = 1.0


def _retry_after(exc: HTTPError) -> float | None:
    value = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return min(float(value), 30.0) if value else None
    except (TypeError, ValueError):
        return None


def api_get(url: str, timeout: int) -> Any:
    """GET JSON, retrying briefly on rate limits, server errors and timeouts."""

    request = Request(url, headers={"User-Agent": f"juice-lyrics/{__version__}", "Accept": "application/json"})
    for attempt in range(API_RETRIES + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code not in RETRYABLE_HTTP_CODES or attempt >= API_RETRIES:
                raise RuntimeError(f"API returned HTTP {exc.code}: {exc.reason}") from exc
            time.sleep(_retry_after(exc) or API_RETRY_DELAY * (2 ** attempt))
        except (URLError, TimeoutError) as exc:
            if attempt >= API_RETRIES:
                reason = getattr(exc, "reason", exc)
                raise RuntimeError(f"Could not reach the Juice WRLD API: {reason}") from exc
            time.sleep(API_RETRY_DELAY * (2 ** attempt))
        except json.JSONDecodeError as exc:
            raise RuntimeError("The API returned invalid JSON") from exc
    raise RuntimeError("Could not reach the Juice WRLD API")  # pragma: no cover


def _write_cache(cache_file, data: Any) -> None:
    """Write atomically so an interrupted write never leaves a corrupt cache."""

    handle, temporary = tempfile.mkstemp(dir=cache_file.parent, prefix=f".{cache_file.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
        os.replace(temporary, cache_file)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _read_cache(cache_file) -> Any | None:
    try:
        return json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _cached_get(settings: Settings, url: str, cache_name: str, refresh: bool) -> Any:
    cache_file = CACHE_DIR / cache_name
    ensure_cache()
    ttl = settings.cache_ttl_hours * 3600
    if not refresh and cache_file.exists() and time.time() - cache_file.stat().st_mtime <= ttl:
        cached = _read_cache(cache_file)
        if cached is not None:
            return cached
    try:
        data = api_get(url, settings.timeout)
    except RuntimeError:
        # Offline or the API is down: an expired copy beats an error screen.
        stale = None if refresh else _read_cache(cache_file)
        if stale is not None:
            return stale
        raise
    try:
        _write_cache(cache_file, data)
    except OSError:
        pass  # the cache is an optimisation; never fail a lookup over it
    time.sleep(settings.delay)
    return data


def search_songs(
    settings: Settings,
    query: str,
    *,
    category: str | None = None,
    era: str | None = None,
    page: int = 1,
    page_size: int = 50,
    refresh: bool = False,
) -> dict[str, Any]:
    params: list[tuple[str, str | int]] = [
        ("search", query),
        ("page_size", page_size),
        ("page", page),
    ]
    if category:
        params.append(("category", category))
    if era:
        params.append(("era", era))
    query_string = urlencode(params)
    # API filter values are case-sensitive (for example, ``DRFL`` works while
    # ``drfl`` does not), so the cache identity must preserve the exact query.
    query_digest = hashlib.sha256(query_string.encode("utf-8")).hexdigest()[:24]
    cache_name = f"catalogue_v3_{query_digest}.json"
    data = _cached_get(
        settings,
        f"{settings.songs_endpoint}?{query_string}",
        cache_name,
        refresh,
    )
    result = data if isinstance(data, dict) else {"results": []}
    return result


def get_categories(settings: Settings, *, refresh: bool = False) -> dict[str, Any]:
    """Return the API's canonical category values and display labels."""

    data = _cached_get(
        settings,
        settings.api_base.rstrip("/") + "/categories/",
        "catalogue_categories_v1.json",
        refresh,
    )
    return data if isinstance(data, dict) else {"categories": []}


def get_eras(settings: Settings, *, refresh: bool = False) -> list[dict[str, Any]]:
    """Read every small era-metadata page without using the song catalogue."""

    eras: list[dict[str, Any]] = []
    page = 1
    while True:
        query_string = urlencode({"page": page, "page_size": 100})
        data = _cached_get(
            settings,
            settings.api_base.rstrip("/") + f"/eras/?{query_string}",
            f"catalogue_eras_v1_page_{page}.json",
            refresh,
        )
        if not isinstance(data, dict):
            break
        values = data.get("results", [])
        if isinstance(values, list):
            eras.extend(value for value in values if isinstance(value, dict))
        if not data.get("next"):
            break
        page += 1
        if page > 20:
            raise RuntimeError("Era metadata pagination exceeded the safety limit")
    return eras


def search_song_names(settings: Settings, title: str, *, refresh: bool = False) -> list[dict[str, Any]]:
    data = search_songs(settings, title, refresh=refresh)
    results = data.get("results", []) if isinstance(data, dict) else []
    return results if isinstance(results, list) else []


def get_song(settings: Settings, song_id: int) -> dict[str, Any]:
    data = api_get(f"{settings.songs_endpoint}{song_id}/", settings.timeout)
    if not isinstance(data, dict):
        raise RuntimeError("API returned an invalid song object")
    return data


def list_all_files(settings: Settings, path: str, *, refresh: bool = False) -> list[dict[str, Any]]:
    """Return the flat, recursive file listing below one hosted folder.

    Uses ``GET /files/list-all/?path=``, which the website itself uses to index
    folders such as ``Session Edits`` and ``Studio Sessions``. The response is
    cached like other catalogue reads so browsing stays cheap.
    """

    query_string = urlencode({"path": path})
    cache_name = f"files_list_all_v1_{cache_key(path)}.json"
    data = _cached_get(
        settings,
        settings.api_base.rstrip("/") + f"/files/list-all/?{query_string}",
        cache_name,
        refresh,
    )
    if not isinstance(data, dict):
        raise RuntimeError("The API returned an invalid file listing")
    items = data.get("items", [])
    if not items and data.get("building"):
        (CACHE_DIR / cache_name).unlink(missing_ok=True)
        raise RuntimeError("The site is still building its file index; try again in a minute")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
