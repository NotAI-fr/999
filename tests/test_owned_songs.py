from __future__ import annotations

import pytest

from juice_lyrics.config.settings import Settings
from juice_lyrics.library.scanner import find_audio_files
from juice_lyrics.services.catalogue import CatalogueSearchResult, LyricAvailability
from juice_lyrics.services.owned_songs import OwnedSongs


def _song(song_id, title, path="same"):
    return CatalogueSearchResult(
        song_id or 1, song_id, title, "unreleased", "JW3", "3:20", (), (),
        f"Unreleased/{title}.mp3" if path == "same" else path, LyricAvailability.NONE, True,
    )


def test_owned_songs_are_found_in_sub_folders_and_versions_stay_apart(tmp_path):
    folder = tmp_path / "music" / "Era"
    folder.mkdir(parents=True)
    for name in ("Neon Rain.mp3", "Broken Neon (v2).mp3", "notes.txt"):
        (folder / name).write_bytes(b"audio")
    owned = OwnedSongs(Settings(music_dir=tmp_path / "music"))

    found = owned.find((
        _song(1, "Neon Rain"), _song(2, "Broken Neon"), _song(3, "Lost"),
        _song(4, "Neon Rain", None), _song(None, "Neon Rain"), _song(5, "notes"),
    ))
    assert found == {"1": folder / "Neon Rain.mp3"}


def test_a_missing_music_folder_means_nothing_is_owned(tmp_path):
    owned = OwnedSongs(Settings(music_dir=tmp_path / "nowhere"))
    assert owned.find((_song(1, "Neon Rain"),)) == {}


@pytest.mark.parametrize("trash", [".stversions", ".Trash-1000/files", "Era/.trash"])
def test_a_deleted_song_in_a_hidden_trash_folder_is_not_owned(tmp_path, trash):
    # A hidden folder above the music folder does not matter.
    root = tmp_path / ".media" / "music"
    (root / trash).mkdir(parents=True)
    (root / trash / "Neon Rain.mp3").write_bytes(b"audio")
    (root / "Lost.mp3").write_bytes(b"audio")
    owned = OwnedSongs(Settings(music_dir=root))
    assert owned.find((_song(1, "Neon Rain"), _song(2, "Lost"))) == {"2": root / "Lost.mp3"}
    assert find_audio_files(root) == [root / "Lost.mp3"]
