from __future__ import annotations

from pathlib import Path

import pytest

from juice_lyrics.acquisition.duplicates import find_duplicate
from juice_lyrics.acquisition.integration import integrate_downloaded_mp3
from juice_lyrics.acquisition.models import AcquisitionItem
from juice_lyrics.api import client as api_client
from juice_lyrics.config.settings import Settings
from juice_lyrics.services.acquisition_queue import get_queue_snapshot
from juice_lyrics.services.catalogue import CatalogueSearchResult, LyricAvailability
from juice_lyrics.services.download_queue import (
    QueueBatchAddItemStatus,
    QueueBatchAddStatus,
    add_batch_to_download_queue,
)
from juice_lyrics.services.session_media import (
    SessionAsset,
    SessionAssetKind,
    SessionIndex,
    asset_destination,
    load_session_index,
    match_song,
    parse_listing,
    plan_session_queue_additions,
    session_media_for_result,
    title_key,
)

API = "https://juicewrldapi.com/juicewrld"

# Shapes copied from GET /files/list-all/?path=... (2026-12-03).
EDIT_ITEMS = [
    {"name": "1. JUICED UP THE EP (Sessions)", "path": "Session Edits/1. JUICED UP THE EP (Sessions)", "type": "directory", "size": 0},
    {"name": "Bout That [Session Edit].mp3", "path": "Session Edits/1. JUICED UP THE EP (Sessions)/Bout That [Session Edit].mp3", "type": "file", "size": 14064182, "fullPath": "Session Edits/1. JUICED UP THE EP (Sessions)/Bout That [Session Edit].mp3"},
    {"name": "Doom [v2] [Session Edit].mp3", "path": "Session Edits/9. Death Race For Love (Sessions)/Doom [v2] [Session Edit].mp3", "type": "file", "size": 100},
    {"name": "Help Me (Sessions).mp3", "path": "Session Edits/8. WRLD ON DRUGS (Sessions)/Help Me (Sessions).mp3", "type": "file", "size": 4148634},
    {"name": "Cite (Star Of The Show) (Sessions).mp4", "path": "Session Edits/Videos/Cite (Star Of The Show) (Sessions).mp4", "type": "file", "size": 1788506348},
    {"name": "Twin [Session Edit].mp3", "path": "Session Edits/7. Goodbye & Good Riddance (Sessions)/Twin [Session Edit].mp3", "type": "file", "size": 10},
    {"name": "Twin [Session Edit].mp3", "path": "Session Edits/9. Death Race For Love (Sessions)/Twin [Session Edit].mp3", "type": "file", "size": 20},
]
FILE_ITEMS = [
    {"name": "Ain't Talkin' Toronto (with RoadRunner GDo) (ProTools).zip", "path": "Studio Sessions/1. JUICED UP THE EP (Sessions)/Ain't Talkin' Toronto (with RoadRunner GDo) (ProTools).zip", "type": "file", "size": 211633454},
    {"name": "Bout That (ProTools).zip", "path": "Studio Sessions/1. JUICED UP THE EP (Sessions)/Bout That (ProTools).zip", "type": "file", "size": 3_100_000_000},
    {"name": "Doom (v2) [ProTools].zip", "path": "Studio Sessions/9. Death Race For Love (Sessions)/Doom (v2) [ProTools].zip", "type": "file", "size": 178413224},
    {"name": "Miracle + Shoot For Love (ProTools).zip", "path": "Studio Sessions/7. Goodbye & Good Riddance (Sessions)/Miracle + Shoot For Love (ProTools).zip", "type": "file", "size": 5},
    {"name": "Don_t Care (ProTools).zip", "path": "Studio Sessions/7. Goodbye & Good Riddance (Sessions)/Don_t Care (ProTools).zip", "type": "file", "size": 6},
    {"name": "desktop.ini", "path": "Studio Sessions/12. Other/desktop.ini", "type": "file", "size": 1},
]
ERAS = {"jute": "JUICED UP THE EP", "DRFL": "Death Race For Love", "GBGR": "Goodbye & Good Riddance", "WOD": "WRLD ON DRUGS"}


def _lister(settings, path, *, refresh=False):
    return {"Session Edits": EDIT_ITEMS, "Studio Sessions": FILE_ITEMS}[path]


def _index() -> SessionIndex:
    return load_session_index(Settings(), lister=_lister)


def _result(song_id: int, title: str, era: str | None, category: str = "recording_session") -> CatalogueSearchResult:
    return CatalogueSearchResult(
        selection_index=song_id, song_id=song_id, title=title, category=category, era=era,
        length=None, artists=("Juice WRLD",), producers=(), media_path=None,
        lyrics=LyricAvailability.SYNCED, downloadable=False,
    )


def test_parse_listing_keeps_only_downloadable_session_media():
    index = _index()
    edits = index.of_kind(SessionAssetKind.EDIT)
    files = index.of_kind(SessionAssetKind.FILES)
    assert {asset.name for asset in edits} == {
        "Bout That [Session Edit].mp3", "Doom [v2] [Session Edit].mp3", "Help Me (Sessions).mp3", "Twin [Session Edit].mp3",
    }
    assert all(asset.path.endswith(".zip") for asset in files)
    assert edits[0].folder == "1. JUICED UP THE EP (Sessions)"
    # Paths outside the expected root are ignored.
    assert parse_listing(SessionAssetKind.EDIT, [{"type": "file", "path": "Compilation/x.mp3", "name": "x.mp3"}]) == ()


def test_title_key_drops_tags_features_and_apostrophes():
    assert title_key("Ain't Talkin' Toronto (with RoadRunner GDo) (ProTools)") == title_key("Ain't Talkin' Toronto (with RoadRunner GDo)")
    assert title_key("Bout That [Session Edit]") == "bout that"


def test_match_song_uses_title_version_and_era():
    index = _index()
    media = match_song(index, title="Bout That", era="JUICED UP THE EP")
    assert [a.name for a in media.edits] == ["Bout That [Session Edit].mp3"]
    assert [a.name for a in media.files] == ["Bout That (ProTools).zip"]

    toronto = match_song(index, title="Ain't Talkin' Toronto (with RoadRunner GDo)", era="JUICED UP THE EP")
    assert toronto.edits == () and len(toronto.files) == 1

    # Versions must agree: "Doom" is not "Doom (v2)".
    assert match_song(index, title="Doom", era="Death Race For Love").empty
    doom = match_song(index, title="Doom (v2)", era="Death Race For Love")
    assert len(doom.edits) == 1 and len(doom.files) == 1

    # Same title in two eras: only the song's own era is used.
    twin = match_song(index, title="Twin", era="Goodbye & Good Riddance")
    assert [a.path for a in twin.edits] == ["Session Edits/7. Goodbye & Good Riddance (Sessions)/Twin [Session Edit].mp3"]
    # Unknown era: both stay visible rather than guessing.
    assert len(match_song(index, title="Twin", era=None).edits) == 2
    # A song from an era with no hosted folder never borrows another era's files.
    assert match_song(index, title="Twin", era="Heartbroken In Hollywood 999").empty


def test_combined_sessions_and_underscore_apostrophes_match():
    index = _index()
    assert [a.name for a in match_song(index, title="Shoot For Love", era="Goodbye & Good Riddance").files] == [
        "Miracle + Shoot For Love (ProTools).zip"
    ]
    assert [a.name for a in match_song(index, title="Don't Care", era="Goodbye & Good Riddance").files] == [
        "Don_t Care (ProTools).zip"
    ]


def test_alternate_titles_only_used_when_primary_title_finds_nothing():
    index = _index()
    media = match_song(index, title="Untitled 4", alternate_titles=["Help Me"], era="WRLD ON DRUGS")
    assert [a.name for a in media.edits] == ["Help Me (Sessions).mp3"]


def test_session_media_for_result_maps_short_era_names():
    media = session_media_for_result(
        Settings(), _result(5, "Bout That", "jute"),
        index_loader=lambda settings, refresh=False: _index(),
        era_loader=lambda settings, refresh=False: ERAS,
    )
    assert len(media.edits) == 1 and len(media.files) == 1


def test_destination_matches_normal_downloads_and_rejects_unsafe_names(tmp_path):
    asset = _index().of_kind(SessionAssetKind.EDIT)[0]
    assert asset_destination(asset, tmp_path) == tmp_path / "Bout That [Session Edit].mp3"
    bad = SessionAsset(SessionAssetKind.EDIT, "..", "Session Edits/x/..", 1, "x")
    with pytest.raises(ValueError):
        asset_destination(bad, tmp_path)


def _lookup(settings, result):
    return session_media_for_result(
        settings, result,
        index_loader=lambda s, refresh=False: _index(),
        era_loader=lambda s, refresh=False: ERAS,
    )


def test_plan_and_queue_session_edit_then_reject_repeat(tmp_path):
    settings = Settings(music_dir=tmp_path / "music")
    jobs = tmp_path / "jobs.json"
    selections = [_result(5, "Bout That", "jute"), _result(6, "Nothing Here", "jute")]

    planned = plan_session_queue_additions(settings, selections, SessionAssetKind.EDIT, jobs_path=jobs, media_lookup=_lookup)
    assert planned.status is QueueBatchAddStatus.READY
    statuses = [entry.status for entry in planned.plan.items]
    assert statuses == [QueueBatchAddItemStatus.ELIGIBLE, QueueBatchAddItemStatus.UNAVAILABLE]
    item = planned.plan.eligible[0].item
    assert item.identifier == "5:session_edit:Bout That [Session Edit]"
    assert item.url == f"{API}/files/download/?path=Session%20Edits/1.%20JUICED%20UP%20THE%20EP%20%28Sessions%29/Bout%20That%20%5BSession%20Edit%5D.mp3"
    assert item.expected_size == 14064182
    assert item.destination == tmp_path / "music" / "Bout That [Session Edit].mp3"

    added = add_batch_to_download_queue(planned.plan, jobs_path=jobs)
    assert added.status is QueueBatchAddStatus.ADDED
    assert len(get_queue_snapshot(jobs).jobs) == 1

    again = plan_session_queue_additions(settings, selections[:1], SessionAssetKind.EDIT, jobs_path=jobs, media_lookup=_lookup)
    assert again.status is QueueBatchAddStatus.NOTHING_TO_ADD
    assert again.plan.items[0].status is QueueBatchAddItemStatus.ALREADY_QUEUED


def test_session_files_already_downloaded_are_skipped(tmp_path):
    settings = Settings(music_dir=tmp_path / "music")
    folder = tmp_path / "music" / "Studio Sessions" / "9. Death Race For Love (Sessions)"
    folder.mkdir(parents=True)
    with (folder / "Doom (v2) [ProTools].zip").open("wb") as handle:
        handle.truncate(178413224)  # sparse file with the size the site reports
    planned = plan_session_queue_additions(
        settings, [_result(7, "Doom (v2)", "DRFL")], SessionAssetKind.FILES,
        jobs_path=tmp_path / "jobs.json", media_lookup=_lookup,
    )
    assert planned.status is QueueBatchAddStatus.NOTHING_TO_ADD
    assert planned.plan.items[0].status is QueueBatchAddItemStatus.ALREADY_DOWNLOADED


def test_session_edit_and_song_are_not_duplicates_of_each_other(tmp_path):
    music = tmp_path / "music"
    edits = music / "Session Edits" / "era"
    edits.mkdir(parents=True)
    (edits / "Bout That [Session Edit].mp3").write_bytes(b"edit")
    song = AcquisitionItem("5", "Bout That", "https://x.invalid/a.mp3", music / "Bout That.mp3")
    assert find_duplicate(song, search_dir=music) is None

    (music / "Bout That.mp3").write_bytes(b"song")
    edit = AcquisitionItem("5:session_edit:Bout That [Session Edit]", "Bout That [Session Edit]",
                           "https://x.invalid/b.mp3", music / "other" / "Bout That [Session Edit].mp3")
    match = find_duplicate(edit, search_dir=music)
    assert match is not None and match.path.name == "Bout That [Session Edit].mp3"
    edit_only_song_folder = AcquisitionItem("5:session_edit:x", "Bout That [Session Edit]", "https://x.invalid/b.mp3", music / "x.mp3")
    (edits / "Bout That [Session Edit].mp3").unlink()
    assert find_duplicate(edit_only_song_folder, search_dir=music) is None


def test_integration_reads_song_id_from_session_identifier(tmp_path):
    path = tmp_path / "Bout That [Session Edit].mp3"
    path.write_bytes(b"not really audio")
    seen = []

    def fetch(song_id):
        seen.append(song_id)
        return {"name": "Bout That", "lyrics": "", "synced_lyrics": ""}

    item = AcquisitionItem("5:session_edit:Bout That [Session Edit]", "Bout That [Session Edit]", "https://x.invalid", path)
    result = integrate_downloaded_mp3(item, song_fetcher=fetch, state={}, notify_rmpc=False)
    assert seen == [5]
    assert result.lyric_type == "NONE"


def test_list_all_files_does_not_cache_a_building_index(tmp_path, monkeypatch):
    monkeypatch.setattr(api_client, "CACHE_DIR", tmp_path / "cache")
    responses = [{"items": [], "total": 0, "base": "Session Edits", "building": True},
                 {"items": EDIT_ITEMS, "total": len(EDIT_ITEMS), "base": "Session Edits"}]
    urls = []

    def fake_get(url, timeout):
        urls.append(url)
        return responses.pop(0)

    monkeypatch.setattr(api_client, "api_get", fake_get)
    settings = Settings(delay=0)
    with pytest.raises(RuntimeError, match="building"):
        api_client.list_all_files(settings, "Session Edits")
    items = api_client.list_all_files(settings, "Session Edits")
    assert len(items) == len(EDIT_ITEMS)
    assert urls[0].endswith("/files/list-all/?path=Session+Edits")
    # Second read comes from cache.
    assert api_client.list_all_files(settings, "Session Edits") == items
    assert len(urls) == 2


def test_cli_acquire_sessions_lists_then_queues(tmp_path, monkeypatch, capsys):
    import juice_lyrics.cli as cli
    import juice_lyrics.services.session_media as session_media

    song = _result(5, "Bout That", "jute")
    monkeypatch.setattr(cli, "search_catalogue", lambda *a, **k: (song,))
    monkeypatch.setattr(session_media, "load_session_index", lambda settings, refresh=False: _index())
    monkeypatch.setattr(session_media, "era_descriptions", lambda settings, refresh=False: ERAS)
    from juice_lyrics.acquisition.jobs import DEFAULT_JOBS_FILE

    had_jobs = DEFAULT_JOBS_FILE.exists()
    before = DEFAULT_JOBS_FILE.read_bytes() if had_jobs else None
    try:
        _run_cli_sessions(cli, tmp_path, capsys)
    finally:
        if had_jobs:
            DEFAULT_JOBS_FILE.write_bytes(before)
        else:
            DEFAULT_JOBS_FILE.unlink(missing_ok=True)


def _run_cli_sessions(cli, tmp_path, capsys):
    settings = cli.load_settings(str(tmp_path), None)
    args = cli.build_parser().parse_args(["--path", str(tmp_path), "acquire", "sessions", "bout that"])
    assert cli.command_acquire(args, settings, False) == 0
    out = capsys.readouterr().out
    assert "edit   Bout That [Session Edit].mp3 · 13.4 MB" in out
    assert "files  Bout That (ProTools).zip · 2.9 GB" in out

    args = cli.build_parser().parse_args(["--path", str(tmp_path), "acquire", "sessions", "bout that", "--index", "1", "--all"])
    assert cli.command_acquire(args, settings, False) == 0
    out = capsys.readouterr().out
    assert "Session edit: Added 1" in out
    assert "Session files: Added 1" in out


def test_session_files_saved_in_the_normal_folder_are_skipped(tmp_path):
    settings = Settings(music_dir=tmp_path / "music")
    (tmp_path / "music").mkdir()
    with (tmp_path / "music" / "Doom (v2) [ProTools].zip").open("wb") as handle:
        handle.truncate(178413224)
    planned = plan_session_queue_additions(
        settings, [_result(7, "Doom (v2)", "DRFL")], SessionAssetKind.FILES,
        jobs_path=tmp_path / "jobs.json", media_lookup=_lookup,
    )
    assert planned.plan.items[0].status is QueueBatchAddItemStatus.ALREADY_DOWNLOADED
