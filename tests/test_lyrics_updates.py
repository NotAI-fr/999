from __future__ import annotations

import json
import struct
from pathlib import Path

from mutagen.flac import FLAC
from mutagen.id3 import ID3, SYLT, USLT

from juice_lyrics.config.settings import Settings
from juice_lyrics.lyrics.engine import DESCRIPTION
from juice_lyrics.services.library_status import (
    LibraryLrcStatus,
    LibraryLyricStatus,
    LibraryMatchStatus,
    LibrarySnapshot,
    LibraryStateStatus,
    LibraryTrack,
)
from juice_lyrics.services.lyrics_updates import (
    LyricsUpdateDependencies,
    LyricsUpdateKind,
    apply_lyrics_updates,
    check_lyrics_updates,
    compare_track,
    fetch_song_records,
)
from juice_lyrics.state import sha256_file

OLD_SYNCED = [("I still see your shadows", 1000), ("in my room", 2500)]
OLD_LRC = "[ar:Juice WRLD]\n[ti:Song]\n\n[00:01.00] I still see your shadows\n[00:02.50] in my room\n"


def _mp3(path: Path, synced=OLD_SYNCED, plain: str | None = None, lrc: str | None = OLD_LRC) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    tags = ID3()
    if synced:
        tags.add(SYLT(encoding=3, lang="eng", format=2, type=1, desc=DESCRIPTION, text=list(synced)))
    if plain is not None:
        tags.add(USLT(encoding=3, lang="eng", desc=DESCRIPTION, text=plain))
    tags.save(path)
    if lrc is not None:
        path.with_suffix(".lrc").write_text(lrc, encoding="utf-8")
    return path


def _flac(path: Path, lyrics: str) -> Path:
    packed = (44_100 << 44) | (1 << 41) | (15 << 36) | 44_100
    info = struct.pack(">HH", 4096, 4096) + b"\0" * 6 + packed.to_bytes(8, "big") + b"\0" * 16
    path.write_bytes(b"fLaC" + b"\x80" + len(info).to_bytes(3, "big") + info)
    audio = FLAC(path)
    audio["TITLE"] = [path.stem]
    audio["LYRICS"] = [lyrics]
    audio.save()
    return path


def _record(song_id=7, synced="[00:01.00] I still see your shadows\n[00:02.50] in my room", lyrics="", name="Song"):
    return {"id": song_id, "name": name, "synced_lyrics": synced, "lyrics": lyrics}


def _track(path: Path, root: Path, song_id) -> LibraryTrack:
    return LibraryTrack(
        reference=str(path.relative_to(root)),
        path=path,
        relative_path=path.relative_to(root),
        filename=path.name,
        title=path.stem,
        duration_seconds=1.0,
        match_status=LibraryMatchStatus.MATCHED if song_id is not None else LibraryMatchStatus.UNMATCHED,
        matched_title=path.stem,
        lyric_status=LibraryLyricStatus.SYNCED,
        lrc_status=LibraryLrcStatus.PRESENT,
        lrc_path=None,
        state_status=LibraryStateStatus.CURRENT,
        catalogue_id=song_id,
    )


def _deps(records: dict[int, dict], calls: list | None = None, **overrides) -> LyricsUpdateDependencies:
    def fetch(settings, song_id):
        if calls is not None:
            calls.append(song_id)
        if song_id not in records:
            raise RuntimeError("API returned HTTP 404: Not Found")
        return records[song_id]

    overrides.setdefault("page_fetcher", lambda settings, query, **kwargs: {"count": 0, "next": None, "results": []})
    return LyricsUpdateDependencies(song_fetcher=fetch, sleeper=lambda _: None, **overrides)


def test_identical_lyrics_are_current(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    assert compare_track(song, _record())[0] is LyricsUpdateKind.CURRENT


def test_changed_words_produce_diff_for_embedded_and_lrc(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    kind, details = compare_track(
        song, _record(synced="[00:01.00] I still see your shadow\n[00:02.50] in my room")
    )
    assert kind is LyricsUpdateKind.CHANGED
    assert details["embedded_changed"] and details["lrc_changed"]
    assert "-I still see your shadows" in details["diff"]
    assert "+I still see your shadow" in details["diff"]
    assert (details["lines_added"], details["lines_removed"]) == (1, 1)


def test_timing_only_fix_is_reported_as_timing(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    kind, details = compare_track(
        song, _record(synced="[00:01.20] I still see your shadows\n[00:02.50] in my room")
    )
    assert kind is LyricsUpdateKind.TIMING
    assert details["timing_changes"] == 1


def test_missing_lrc_is_an_addition(tmp_path):
    song = _mp3(tmp_path / "Song.mp3", lrc=None)
    kind, details = compare_track(song, _record())
    assert kind is LyricsUpdateKind.ADDED
    assert details["lrc_changed"] and not details["embedded_changed"]


def test_site_without_lyrics_never_removes_local_lyrics(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    assert compare_track(song, _record(synced="", lyrics=""))[0] is LyricsUpdateKind.NO_SITE_LYRICS
    # Plain-only site text must not downgrade a synced MP3 either.
    assert compare_track(song, _record(synced="", lyrics="other words"))[0] is LyricsUpdateKind.CURRENT


def test_flac_plain_lyrics_change(tmp_path):
    song = _flac(tmp_path / "Rental.flac", "old line")
    kind, details = compare_track(song, _record(synced="", lyrics="new line\r\n"))
    assert kind is LyricsUpdateKind.CHANGED and details["embedded_changed"]
    assert compare_track(song, _record(synced="", lyrics="old line  \n"))[0] is LyricsUpdateKind.CURRENT


def test_small_libraries_fetch_per_song_and_report_missing(tmp_path):
    calls: list[int] = []
    records, errors, requests, strategy = fetch_song_records(
        Settings(music_dir=tmp_path), ["7", "8", "7"], dependencies=_deps({7: _record()}, calls)
    )
    assert calls == [7, 8] and requests == 2 and strategy == "per-song"
    assert set(records) == {"7"} and errors == {"8": "not found in the catalogue"}


def test_large_libraries_walk_catalogue_pages_and_stop_early(tmp_path):
    pages = {
        1: {"count": 300, "next": "p2", "results": [{"id": i} for i in range(1, 101)]},
        2: {"count": 300, "next": "p3", "results": [{"id": i} for i in range(101, 201)]},
        3: {"count": 300, "next": None, "results": [{"id": i} for i in range(201, 301)]},
    }
    seen: list[int] = []

    def page_fetcher(settings, query, *, page, page_size, refresh):
        seen.append(page)
        assert query == "" and page_size == 100 and refresh
        return pages[page]

    deps = LyricsUpdateDependencies(page_fetcher=page_fetcher, song_fetcher=lambda *_: 1 / 0)
    records, errors, requests, strategy = fetch_song_records(
        Settings(music_dir=tmp_path), [str(i) for i in range(50, 150)], dependencies=deps, per_song_limit=10
    )
    assert seen == [1, 2] and requests == 2 and strategy == "catalogue pages"
    assert len(records) == 100 and not errors


def test_catalogue_walk_failure_falls_back_to_per_song(tmp_path):
    calls: list[int] = []

    def broken(*args, **kwargs):
        raise RuntimeError("offline")

    deps = _deps({1: _record(1), 2: _record(2)}, calls, page_fetcher=broken)
    records, errors, _, strategy = fetch_song_records(
        Settings(music_dir=tmp_path), ["1", "2"], dependencies=deps, per_song_limit=1
    )
    assert calls == [1, 2] and set(records) == {"1", "2"} and not errors
    assert strategy == "catalogue pages + per-song"


def _setup_library(tmp_path, *, locked=False):
    root = tmp_path / "music"
    song = _mp3(root / "Album" / "Song.mp3")
    other = _mp3(root / "Other.mp3")
    unknown = _mp3(root / "Unknown.mp3")
    state_file = tmp_path / "state.json"
    entry = {"sha256": sha256_file(song), "song_id": 7, "api_name": "Song", "lyric_type": "SYLT"}
    if locked:
        entry.update({"identity_source": "manual", "identity_locked": True})
    state_file.write_text(
        json.dumps(
            {
                "files": {
                    "Album/Song.mp3": entry,
                    "Other.mp3": {"sha256": sha256_file(other), "song_id": 8, "lyric_type": "SYLT"},
                }
            }
        ),
        encoding="utf-8",
    )
    snapshot = LibrarySnapshot(
        root,
        True,
        (_track(song, root, 7), _track(other, root, 8), _track(unknown, root, None)),
    )
    return root, song, other, state_file, snapshot


def _backup_deps(tmp_path, records, calls=None):
    backups = tmp_path / "backups"

    def root_factory():
        backups.mkdir(exist_ok=True)
        return backups

    def manifest(root, entries):
        (root / "manifest.json").write_text(json.dumps(entries), encoding="utf-8")

    return _deps(records, calls, backup_root_factory=root_factory, manifest_writer=manifest, rmpc_notifier=lambda paths: 0)


def test_check_then_apply_updates_files_backup_and_state(tmp_path):
    root, song, other, state_file, snapshot = _setup_library(tmp_path, locked=True)
    new = "[00:01.00] I still see your shadow\n[00:03.00] in my room"
    deps = _backup_deps(tmp_path, {7: _record(7, synced=new), 8: _record(8)})
    settings = Settings(music_dir=root)
    original_bytes = song.read_bytes()
    original_lrc = song.with_suffix(".lrc").read_text(encoding="utf-8")

    report = check_lyrics_updates(settings, snapshot=snapshot, state_file=state_file, dependencies=deps)
    assert report.identified_tracks == 2 and report.unidentified_tracks == 1
    assert [update.song_id for update in report.actionable] == ["7"]
    assert report.count(LyricsUpdateKind.CURRENT) == 1
    # Checking is read-only.
    assert song.read_bytes() == original_bytes

    result = apply_lyrics_updates(settings, report.actionable, state_file=state_file, dependencies=deps)
    assert result.updated == 1 and result.failed == 0

    frames = ID3(song).getall("SYLT")
    assert [tuple(item) for item in frames[0].text] == [("I still see your shadow", 1000), ("in my room", 3000)]
    lrc = song.with_suffix(".lrc").read_text(encoding="utf-8")
    assert "[00:03.00] in my room" in lrc
    assert not (tmp_path / "backups" / "Album" / "Song.mp3").exists()
    saved = json.loads((tmp_path / "backups" / "Album" / "Song.mp3.lyrics.json").read_text(encoding="utf-8"))
    assert saved["embedded"]["synced"] == [list(line) for line in OLD_SYNCED]
    assert (tmp_path / "backups" / "Album" / "Song.lrc").read_text(encoding="utf-8") == original_lrc

    entry = json.loads(state_file.read_text(encoding="utf-8"))["files"]["Album/Song.mp3"]
    assert entry["sha256"] == sha256_file(song)
    assert entry["identity_locked"] is True and entry["song_id"] == 7

    # A second check finds nothing left to do.
    again = check_lyrics_updates(settings, snapshot=snapshot, state_file=state_file, dependencies=deps)
    assert not again.actionable


def test_apply_skips_files_changed_since_check(tmp_path):
    root, song, _, state_file, snapshot = _setup_library(tmp_path)
    deps = _backup_deps(tmp_path, {7: _record(7, synced="[00:01.00] new words"), 8: _record(8)})
    settings = Settings(music_dir=root)
    report = check_lyrics_updates(settings, snapshot=snapshot, state_file=state_file, dependencies=deps)
    song.with_suffix(".lrc").write_text("[00:01.00] edited by hand\n", encoding="utf-8")

    result = apply_lyrics_updates(settings, report.actionable, state_file=state_file, dependencies=deps)
    assert result.updated == 0 and "changed since the check" in result.items[0].message
    assert result.backup_path is None
    assert ID3(song).getall("SYLT")[0].text[0][0] == "I still see your shadows"


def test_failed_verification_restores_the_original_file(tmp_path):
    root, song, _, state_file, snapshot = _setup_library(tmp_path)
    deps = _backup_deps(tmp_path, {7: _record(7, synced="[00:01.00] new words"), 8: _record(8)})
    deps.verifier = lambda path: (False, "broken")
    settings = Settings(music_dir=root)
    before = song.read_bytes()
    state_before = state_file.read_text(encoding="utf-8")
    report = check_lyrics_updates(settings, snapshot=snapshot, state_file=state_file, dependencies=deps)

    result = apply_lyrics_updates(settings, report.actionable, state_file=state_file, dependencies=deps)
    assert result.updated == 0 and "verification failed" in result.items[0].message
    assert song.read_bytes() == before
    assert "I still see your shadows" in song.with_suffix(".lrc").read_text(encoding="utf-8")
    assert state_file.read_text(encoding="utf-8") == state_before


def test_songs_removed_from_catalogue_are_reported_not_failed(tmp_path):
    root, _, _, state_file, snapshot = _setup_library(tmp_path)
    deps = _deps({7: _record(7)})
    report = check_lyrics_updates(Settings(music_dir=root), snapshot=snapshot, state_file=state_file, dependencies=deps)
    assert report.count(LyricsUpdateKind.NOT_IN_CATALOGUE) == 1
    assert report.count(LyricsUpdateKind.FAILED) == 0


def test_cli_previews_by_default_and_applies_filtered_selection_with_yes(tmp_path, monkeypatch, capsys):
    from juice_lyrics import cli, cli_lyrics_updates
    from juice_lyrics.services.lyrics_updates import LyricsApplyItem, LyricsApplyResult, LyricsUpdate, LyricsUpdateReport

    def update(name):
        return LyricsUpdate(tmp_path / f"{name}.mp3", f"{name}.mp3", name, "1", LyricsUpdateKind.CHANGED,
                            embedded_changed=True, diff=("-a", "+b"), lines_added=1, lines_removed=1)

    report = LyricsUpdateReport((update("Alpha"), update("Beta")), 2, 0, 2, "per-song")
    applied = []
    monkeypatch.setattr(cli_lyrics_updates, "check_lyrics_updates", lambda settings, progress=None: report)
    monkeypatch.setattr(
        cli_lyrics_updates,
        "apply_lyrics_updates",
        lambda settings, chosen, progress=None: applied.append(chosen)
        or LyricsApplyResult(tuple(LyricsApplyItem(u.path, True, "ok") for u in chosen), tmp_path / "b"),
    )
    (tmp_path / "music").mkdir()

    assert cli.main(["--path", str(tmp_path / "music"), "lyrics-updates", "--diff"]) == 0
    out = capsys.readouterr().out
    assert "2 updates available" in out and "+b" in out and "No files changed" in out
    assert not applied

    assert cli.main(["--path", str(tmp_path / "music"), "lyrics-updates", "--apply", "--yes", "--only", "beta"]) == 0
    assert [u.title for u in applied[0]] == ["Beta"]
    assert "Updated 1" in capsys.readouterr().out


# --------------------------------------------------------------------------
# Plain -> synced upgrades


def test_plain_mp3_gets_synced_upgrade_when_site_adds_timing(tmp_path):
    song = _mp3(tmp_path / "Song.mp3", synced=None, plain="I still see your shadows\nin my room", lrc=None)
    kind, details = compare_track(song, _record())
    assert kind is LyricsUpdateKind.SYNCED and details["embedded_changed"] and details["lrc_changed"]


def test_plain_mp3_with_changed_words_and_new_timing_is_still_an_upgrade(tmp_path):
    song = _mp3(tmp_path / "Song.mp3", synced=None, plain="old words\nin my room", lrc=None)
    kind, details = compare_track(song, _record(lyrics=""))
    assert kind is LyricsUpdateKind.SYNCED
    assert "+I still see your shadows" in details["diff"]


def test_plain_flac_gets_synced_upgrade_as_lrc(tmp_path):
    song = _flac(tmp_path / "Rental.flac", "I still see your shadows\nin my room")
    kind, details = compare_track(song, _record())
    assert kind is LyricsUpdateKind.SYNCED and details["lrc_changed"]


# --------------------------------------------------------------------------
# Recognising songs that have no stored identity (for example edited tags)


def _catalogue_pages(*records):
    def fetch(settings, query, *, page, page_size, refresh):
        return {"count": len(records), "next": None, "results": list(records)}

    return fetch


def test_check_recognises_edited_files_by_site_filename_and_apply_records_identity(tmp_path):
    root = tmp_path / "music"
    song = _mp3(root / "Unreleased" / "24 Hours.mp3", synced=None, plain="I still see your shadows\nin my room", lrc=None)
    state_file = tmp_path / "state.json"
    # 999 downloaded it, then the tags were edited: the stored hash no longer matches.
    state_file.write_text(json.dumps({"files": {"Unreleased/24 Hours.mp3": {"sha256": "old", "song_id": 1}}}), encoding="utf-8")
    track = _track(song, root, None)
    record = dict(_record(94760, name="24 Hours"), path="Compilation/2. Unreleased/24 Hours.mp3", length="0:01")
    decoy = dict(_record(5, name="24 Hours (Remix)"), path="Compilation/24 Hours (Remix).mp3", length="0:01")
    deps = _backup_deps(tmp_path, {})
    deps.page_fetcher = _catalogue_pages(record, decoy)
    settings = Settings(music_dir=root)

    report = check_lyrics_updates(settings, snapshot=LibrarySnapshot(root, True, (track,)), state_file=state_file, dependencies=deps)
    assert report.identified_tracks == 1 and report.unidentified_tracks == 0 and report.recognised_tracks == 1
    [update] = report.actionable
    assert update.song_id == "94760" and update.kind is LyricsUpdateKind.SYNCED
    assert update.identity_method == "catalogue filename"

    result = apply_lyrics_updates(settings, report.actionable, state_file=state_file, dependencies=deps)
    assert result.updated == 1
    entry = json.loads(state_file.read_text(encoding="utf-8"))["files"]["Unreleased/24 Hours.mp3"]
    assert entry["song_id"] == 94760 and entry["api_name"] == "24 Hours"
    assert entry["sha256"] == sha256_file(song) and entry["identity_source"] == "catalogue filename"
    assert song.with_suffix(".lrc").is_file()


def test_check_skips_songs_it_cannot_recognise_with_certainty(tmp_path):
    root = tmp_path / "music"
    song = _mp3(root / "Lucid Dreams (Edited).mp3")
    track = _track(song, root, None)
    records = (
        dict(_record(1, name="Lucid Dreams"), path="Compilation/Lucid Dreams.mp3", length="0:01"),
        dict(_record(2, name="lucid dreams (forget me)", synced="[00:01.00] other words"), path="Compilation/lucid dreams (forget me).mp3", length="0:01"),
    )
    deps = _deps({})
    deps.page_fetcher = _catalogue_pages(*records)
    report = check_lyrics_updates(Settings(music_dir=root), snapshot=LibrarySnapshot(root, True, (track,)), dependencies=deps)
    assert report.identified_tracks == 0 and report.unidentified_tracks == 1 and not report.updates
    assert "1 skipped: not recognised in the catalogue" in report.summary


def test_report_lists_skipped_songs_with_a_reason_and_cli_shows_them(tmp_path, monkeypatch, capsys):
    root = tmp_path / "music"
    song = _mp3(root / "Purple Potion.mp3")
    deps = _deps({})
    deps.page_fetcher = _catalogue_pages(dict(_record(1, name="Other"), path="Compilation/Other.mp3", length="0:01"))
    report = check_lyrics_updates(
        Settings(music_dir=root), snapshot=LibrarySnapshot(root, True, (_track(song, root, None),)), dependencies=deps
    )
    [skipped] = report.skipped
    assert skipped.reference == "Purple Potion.mp3"
    assert "no site song has this file name" in skipped.reason

    from juice_lyrics import cli, cli_lyrics_updates

    monkeypatch.setattr(cli_lyrics_updates, "check_lyrics_updates", lambda settings, progress=None: report)
    assert cli.main(["--path", str(root), "lyrics-updates", "--skipped"]) == 0
    out = capsys.readouterr().out
    assert "Purple Potion.mp3" in out and "no site song has this file name" in out


def test_unrecognised_session_edit_is_checked_through_the_session_listing(tmp_path):
    from juice_lyrics.services.session_media import SessionAsset, SessionAssetKind

    root = tmp_path / "music"
    song = _mp3(root / "Bout That [Session Edit].mp3", lrc=None)
    deps = _deps({})
    deps.page_fetcher = _catalogue_pages(
        dict(_record(5, name="Bout That"), path="Compilation/Bout That.mp3", length="9:00", era={"name": "JUTE"})
    )
    deps.session_assets_loader = lambda settings: [SessionAsset(
        SessionAssetKind.EDIT, "Bout That [Session Edit].mp3",
        "Session Edits/1. JUICED UP THE EP (Sessions)/Bout That [Session Edit].mp3", 1, "1. JUICED UP THE EP (Sessions)")]
    deps.era_loader = lambda settings: {"JUTE": "JUICED UP THE EP"}
    report = check_lyrics_updates(
        Settings(music_dir=root), snapshot=LibrarySnapshot(root, True, (_track(song, root, None),)), dependencies=deps
    )
    assert report.unidentified_tracks == 0 and report.recognised_tracks == 1
    [update] = report.updates
    assert update.song_id == "5" and update.identity_method == "session edit"
