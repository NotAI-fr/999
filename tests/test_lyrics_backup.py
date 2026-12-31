"""Backups that only hold the old lyrics."""

from __future__ import annotations

import json

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TPE1
from test_lyrics_updates import OLD_LRC, OLD_SYNCED, _flac, _mp3

from juice_lyrics.backup import lyrics as store
from juice_lyrics.backup import manager
from juice_lyrics.lyrics.engine import embed_lyrics

SOUND = b"\xff\xfb\x90\x00" + b"sound" * 400


@pytest.fixture
def backups(tmp_path, monkeypatch):
    monkeypatch.setattr(manager, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(manager, "DATA_DIR", tmp_path)
    return tmp_path / "backups"


def _song(path):
    _mp3(path, plain="old plain")
    path.write_bytes(path.read_bytes() + SOUND)
    return path


def _save(song, music):
    root = manager.make_backup_root()
    store.save_lyrics(song, root, music)
    manager.write_manifest(root, [{"file": str(song)}])
    return root


def _update(song):
    embed_lyrics(song, [("new words", 900)], "")
    song.with_suffix(".lrc").write_text("[00:00.90] new words\n")


def test_going_back_restores_lyrics_but_keeps_tags_and_can_be_undone(tmp_path, backups):
    music = tmp_path / "music"
    song = _song(music / "Era" / "Song.mp3")
    root = _save(song, music)
    _update(song)
    tags = ID3(song)
    tags.add(TPE1(3, ["Juice WRLD", "Guest"]))
    tags.save(song)

    record = manager.list_backups(backups)[0]
    assert (record.file_count, record.full_copies) == (1, False) and record.size < 2000
    assert manager.restore_backup(root, music) == 1

    embedded = store.read_embedded(song)
    assert embedded == {"synced": [list(line) for line in OLD_SYNCED], "text": ["old plain"]}
    assert ID3(song)["TPE1"].text == ["Juice WRLD", "Guest"] and song.read_bytes().endswith(SOUND)
    assert song.with_suffix(".lrc").read_text() == OLD_LRC

    undo = [record for record in manager.list_backups(backups) if record.path != root]
    assert len(undo) == 1 and not undo[0].full_copies
    assert manager.restore_backup(undo[0].path, music) == 1
    assert store.read_embedded(song)["synced"] == [["new words", 900]]
    assert "new words" in song.with_suffix(".lrc").read_text()


def test_a_song_that_was_cut_or_moved_is_left_alone(tmp_path, backups):
    music = tmp_path / "music"
    cut, gone = _song(music / "Cut.mp3"), _song(music / "Gone.mp3")
    root = manager.make_backup_root()
    for song in (cut, gone):
        store.save_lyrics(song, root, music)
    manager.write_manifest(root, [{"file": "both"}])
    _update(cut)
    cut.write_bytes(cut.read_bytes()[:-100])
    gone.unlink()
    before = cut.read_bytes(), cut.with_suffix(".lrc").read_text()

    assert manager.restore_backup(root, music) == 0
    assert (cut.read_bytes(), cut.with_suffix(".lrc").read_text()) == before
    assert [record.path for record in manager.list_backups(backups)] == [root]


def test_flac_without_lyrics_gets_none_back(tmp_path, backups):
    music = tmp_path / "music"
    music.mkdir()
    song = _flac(music / "Song.flac", "old line")
    audio = FLAC(song)
    del audio["LYRICS"]
    audio.save()
    root = _save(song, music)
    embed_lyrics(song, [], "new line")
    assert manager.restore_backup(root, music) == 1
    assert "lyrics" not in FLAC(song) and FLAC(song)["title"] == ["Song"]


def test_a_failed_restore_leaves_the_song_as_it_was(tmp_path, backups, monkeypatch):
    music = tmp_path / "music"
    song = _song(music / "Song.mp3")
    root = _save(song, music)
    _update(song)
    before = song.read_bytes()

    def broken(path, lyrics):
        path.write_bytes(b"half a file")
        raise OSError("disk full")

    monkeypatch.setattr(store, "_write_embedded", broken)
    with pytest.raises(OSError, match="disk full"):
        manager.restore_backup(root, music)
    assert song.read_bytes() == before
    assert json.loads((root / "Song.mp3.lyrics.json").read_text())["version"] == 1
