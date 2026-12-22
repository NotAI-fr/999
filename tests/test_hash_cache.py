import json
import os

import pytest

from juice_lyrics.config.settings import Settings
from juice_lyrics.services import hash_cache, library_status
from juice_lyrics.services.hash_cache import HashCache, forget_hashes
from juice_lyrics.state import sha256_file


@pytest.fixture
def reads(monkeypatch):
    seen = []

    def counted(path):
        seen.append(path.name)
        return sha256_file(path)

    monkeypatch.setattr(hash_cache, "sha256_file", counted)
    monkeypatch.setattr(hash_cache, "_SETTLE_SECONDS", -1)
    forget_hashes()
    yield seen
    forget_hashes()


def test_unchanged_file_is_read_once_across_runs(tmp_path, reads):
    song, cache_file = tmp_path / "a.mp3", tmp_path / "cache.json"
    song.write_bytes(b"one")
    first = HashCache(cache_file)
    digest = first(song)
    first.save()

    assert HashCache(cache_file)(song) == digest
    assert reads == ["a.mp3"]


def test_edit_that_keeps_size_and_modified_time_is_still_noticed(tmp_path, reads):
    song, cache_file = tmp_path / "a.mp3", tmp_path / "cache.json"
    song.write_bytes(b"one")
    info = song.stat()
    cache = HashCache(cache_file)
    cache(song)
    cache.save()
    replacement = tmp_path / "b.tmp"
    replacement.write_bytes(b"two")
    os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
    os.replace(replacement, song)

    assert HashCache(cache_file)(song) == sha256_file(song)
    assert reads == ["a.mp3", "a.mp3"]


def test_just_written_file_is_not_remembered(tmp_path, reads, monkeypatch):
    monkeypatch.setattr(hash_cache, "_SETTLE_SECONDS", 60)
    song, cache_file = tmp_path / "a.mp3", tmp_path / "cache.json"
    song.write_bytes(b"one")
    cache = HashCache(cache_file)
    cache(song)
    cache.save()

    assert not cache_file.exists()


@pytest.mark.parametrize("content", ["not json", "[]", '{"x": 1}'])
def test_damaged_cache_is_ignored(tmp_path, reads, content):
    song, cache_file = tmp_path / "a.mp3", tmp_path / "cache.json"
    song.write_bytes(b"one")
    cache_file.write_text(content.replace("x", str(song)), encoding="utf-8")

    assert HashCache(cache_file)(song) == sha256_file(song)


def test_dashboard_and_library_share_one_read_until_forgotten(tmp_path, reads):
    music = tmp_path / "music"
    music.mkdir()
    song = music / "a.mp3"
    song.write_bytes(b"one")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"files": {"a.mp3": {"sha256": sha256_file(song), "song_id": 1}}}))
    settings = Settings(music_dir=music)
    verifier = lambda path: (True, "SYLT")

    status = library_status.get_library_status(settings, state_file=state, backup_dir=tmp_path / "b", verifier=verifier)
    snapshot = library_status.get_library_snapshot(settings, state_file=state, verifier=verifier)
    assert status.new_or_changed_count == 0
    assert snapshot.tracks[0].state_status is library_status.LibraryStateStatus.CURRENT
    assert reads == ["a.mp3"]

    forget_hashes()
    library_status.get_library_snapshot(settings, state_file=state, verifier=verifier)
    assert reads == ["a.mp3", "a.mp3"]
