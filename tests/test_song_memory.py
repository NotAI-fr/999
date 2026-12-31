"""Songs keep their identity through edits, and the user's own lyrics are kept."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TPE1
from test_lyrics_updates import OLD_LRC, _deps, _flac, _mp3, _record, _track

from juice_lyrics.config.settings import Settings
from juice_lyrics.library.sound import sound_hash
from juice_lyrics.services.library_identity import IdentityBackfillDependencies
from juice_lyrics.services.library_index_sync import LibraryIndexSyncDependencies, sync_library_index
from juice_lyrics.services.library_status import LibraryMatchStatus, LibrarySnapshot, get_library_snapshot
from juice_lyrics.services.library_sync import LibrarySyncDependencies, LibrarySyncOptions, MatchOutcome, plan_library_sync
from juice_lyrics.services.lyrics_updates import apply_lyrics_updates, check_lyrics_updates
from juice_lyrics.services.manual_identity import set_manual_identity
from juice_lyrics.services.song_memory import Stopped, needs_recognising, own_lyrics, remember_site_lyrics

SOUND = b"\xff\xfb\x90\x00" + b"sound" * 400


def _song(path: Path, sound: bytes = SOUND, artists=("Juice WRLD",)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(sound)
    _retag(path, *artists)
    return path


def _retag(path: Path, *artists: str) -> None:
    tags = ID3()
    tags.add(TPE1(3, list(artists)))
    tags.save(path)


class Library:
    """A small music folder, and a site that only knows what a test allows."""

    def __init__(self, root: Path) -> None:
        self.settings = Settings(music_dir=root / "music")
        self.state = root / "state.json"
        self.site: dict[str, int] = {}
        self.searches: list[str] = []

    def song(self, name: str, *args, **kwargs) -> Path:
        return _song(Path(self.settings.music_dir) / name, *args, **kwargs)

    def snapshot(self) -> LibrarySnapshot:
        return get_library_snapshot(self.settings, state_file=self.state)

    def sync(self, **kwargs):
        def search(settings, query, refresh=False):
            self.searches.append(query)
            return [{"id": self.site[query], "name": query}] if query in self.site else []

        return sync_library_index(self.settings, state_file=self.state, dependencies=LibraryIndexSyncDependencies(
            identity=IdentityBackfillDependencies(
                searcher=search, search_title=lambda path: path.stem,
                matcher=lambda settings, path, results, query: (results[0] if results else None, 0, [], []),
            ),
        ), **kwargs)

    def entry(self, name: str) -> dict:
        return json.loads(self.state.read_text())["files"][name]


@pytest.fixture
def library(tmp_path) -> Library:
    return Library(tmp_path)


def test_the_sound_stays_the_same_when_only_tags_change(tmp_path):
    song = _song(tmp_path / "a.mp3")
    before = sound_hash(song)
    _retag(song, "Juice WRLD", "Someone else", "A much longer name " * 200)
    assert sound_hash(song) == before
    song.write_bytes(song.read_bytes() + b"TAG" + b"x" * 125)
    assert sound_hash(song) == before
    song.write_bytes(song.read_bytes().replace(b"soundsound", b"sound", 1))
    assert sound_hash(song) != before

    flac = _flac(tmp_path / "b.flac", "words")
    flac.write_bytes(flac.read_bytes() + b"\xff\xf8frames")
    before = sound_hash(flac)
    from mutagen.flac import FLAC
    audio = FLAC(flac)
    audio["ARTIST"] = ["One", "Two"]
    audio.save()
    assert before is not None and sound_hash(flac) == before

    def atom(kind: bytes, body: bytes) -> bytes:
        return (len(body) + 8).to_bytes(4, "big") + kind + body

    m4a = tmp_path / "c.m4a"
    m4a.write_bytes(atom(b"ftyp", b"M4A ") + atom(b"moov", b"tags") + atom(b"mdat", b"frames"))
    before = sound_hash(m4a)
    m4a.write_bytes(atom(b"ftyp", b"M4A ") + atom(b"mdat", b"frames") + atom(b"moov", b"longer tags"))
    assert before is not None and sound_hash(m4a) == before


def test_no_checksum_for_something_that_is_not_audio(tmp_path):
    for name in ("a.mp3", "b.flac", "c.m4a"):
        (tmp_path / name).write_bytes(b"not audio at all")
        assert sound_hash(tmp_path / name) is None


def test_retagged_and_renamed_songs_are_recognised_without_the_site(library):
    first, second = library.song("One.mp3"), library.song("Two.mp3", SOUND + b"two")
    library.site = {"One": 1, "Two": 2}
    assert library.sync().identified == 2
    assert not needs_recognising(library.settings, library.snapshot(), library.state)

    library.site, library.searches = {}, []
    _retag(first, "Juice WRLD", "Guest")
    second.rename(second.with_name("Renamed.mp3"))
    _retag(second.with_name("Renamed.mp3"), "Juice WRLD", "Guest")
    assert library.snapshot().unmatched_count == 2
    assert needs_recognising(library.settings, library.snapshot(), library.state)

    result = library.sync()
    assert result.identified == 2 and result.snapshot.unmatched_count == 0 and not library.searches
    assert (library.entry("One.mp3")["song_id"], library.entry("Renamed.mp3")["song_id"]) == (1, 2)
    assert not needs_recognising(library.settings, library.snapshot(), library.state)


def test_another_song_under_the_same_name_inherits_nothing(library):
    library.song("One.mp3")
    library.site = {"One": 1}
    library.sync()
    library.site = {}
    library.song("One.mp3", SOUND + b"another recording")
    assert library.sync().snapshot.unmatched_count == 1
    assert "song_id" not in library.entry("One.mp3")


def test_a_choice_by_hand_survives_new_tags_but_not_new_sound(library):
    song = library.song("One.mp3")
    set_manual_identity(library.settings, library.snapshot().tracks[0], song_id=9, api_name="Mine", state_file=library.state)
    _retag(song, "Juice WRLD", "Guest")
    track = library.sync().snapshot.tracks[0]
    assert track.match_status is LibraryMatchStatus.MATCHED and track.identity_locked and track.catalogue_id == 9

    # A corrected choice wins over what was remembered before.
    set_manual_identity(library.settings, track, song_id=10, api_name="Corrected", state_file=library.state)
    _retag(song, "Juice WRLD")
    assert library.sync().snapshot.tracks[0].catalogue_id == 10

    library.song("One.mp3", SOUND + b"cut")
    assert library.sync().snapshot.unmatched_count == 1


def test_records_that_disagree_about_a_sound_are_not_used(library):
    for name in ("One.mp3", "Two.mp3"):
        library.song(name)
    library.site = {"One": 1, "Two": 2}
    library.sync()
    library.site = {}
    library.song("Three.mp3")
    result = library.sync()
    assert [track.filename for track in result.snapshot.tracks if track.match_status is LibraryMatchStatus.UNMATCHED] == ["Three.mp3"]


def test_closing_does_not_wait_for_every_song(library):
    library.song("One.mp3")
    with pytest.raises(Stopped):
        library.sync(stopped=lambda: True)


# -- the user's own lyrics -----------------------------------------------------

CHANGED = "[00:01.00] I still see your shadow\n[00:02.50] in my room"


def _check(tmp_path, entry, *, length="0:01", record=CHANGED):
    song = tmp_path / "Song.mp3"
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"files": {"Song.mp3": entry}}))
    snapshot = LibrarySnapshot(tmp_path, True, (_track(song, tmp_path, 7),))
    site = {7: {**_record(synced=record), "length": length}}
    settings = Settings(music_dir=tmp_path)
    return settings, state, check_lyrics_updates(settings, snapshot=snapshot, state_file=state, dependencies=_deps(site))


def test_an_edited_lrc_is_left_out_of_update_all(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    settings, state, _ = _check(tmp_path, {"song_id": 7})
    assert remember_site_lyrics(settings, [song], state)
    entry = json.loads(state.read_text())["files"]["Song.mp3"]
    assert _check(tmp_path, entry)[2].preselected  # Only the site changed.

    song.with_suffix(".lrc").write_text("[ar:Someone]\n" + OLD_LRC)
    assert _check(tmp_path, entry)[2].preselected  # Not the lyrics themselves.

    song.with_suffix(".lrc").write_text(OLD_LRC.replace("00:02.50", "00:01.50"))
    report = _check(tmp_path, entry)[2]
    assert not report.preselected and [update.own_version for update in report.actionable] == ["edited"]


def test_a_cut_song_is_left_out_even_when_it_was_cut_long_ago(tmp_path):
    _mp3(tmp_path / "Song.mp3")
    report = _check(tmp_path, {"song_id": 7}, length="3:00")[2]
    assert not report.preselected and report.actionable[0].own_version == "length"
    _mp3(tmp_path / "Song.mp3", synced=None, lrc=None).with_suffix(".lrc").unlink()
    assert _check(tmp_path, {"song_id": 7}, length="3:00")[2].preselected  # Nothing to lose.


def test_an_update_the_user_picked_becomes_the_new_starting_point(tmp_path):
    from juice_lyrics.state import sha256_file
    song = _mp3(tmp_path / "Song.mp3")
    entry = {"song_id": 7, "sha256": sha256_file(song), "lyrics_sha256": "of other lines"}
    settings, state, report = _check(tmp_path, entry)
    deps = replace(_deps({}), backup_root_factory=lambda: tmp_path / "backup", rmpc_notifier=lambda paths: 0)
    assert apply_lyrics_updates(settings, report.actionable, state_file=state, dependencies=deps).updated == 1
    entry = json.loads(state.read_text())["files"]["Song.mp3"]
    assert own_lyrics(song, {}, entry, duration=None, tolerance=3) is None


def test_finding_lyrics_for_every_song_keeps_the_users_own(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    (tmp_path / "state.json").write_text(json.dumps({"files": {"Song.mp3": {"lyrics_sha256": "of other lines"}}}))
    deps = LibrarySyncDependencies(
        searcher=lambda settings, title, refresh=False: [_record(synced=CHANGED)],
        matcher=lambda settings, path, results, title: (results[0], 100, [], []),
        search_title=lambda path: path.stem,
    )

    def plan(**kwargs):
        options = LibrarySyncOptions.from_settings(
            Settings(music_dir=tmp_path), dry_run=True, refresh=True, rmpc_enabled=True,
            state_file=tmp_path / "state.json", **kwargs)
        return plan_library_sync(options, dependencies=deps)

    everything = plan()
    assert everything.ready_files == 0 and everything.own_files == 1
    chosen = plan(selected_paths=(song,))
    assert chosen.tracks[0].outcome is MatchOutcome.MATCHED and chosen.tracks[0].own_version == "edited"
