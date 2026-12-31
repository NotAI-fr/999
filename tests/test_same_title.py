"""Different songs with the same title, told apart by the site's song ID."""

from __future__ import annotations

import json

import pytest

from juice_lyrics import state
from juice_lyrics.acquisition.duplicates import find_duplicate
from juice_lyrics.acquisition.jobs import JobStore
from juice_lyrics.config.settings import Settings
from juice_lyrics.services.catalogue import CatalogueSearchResult, LyricAvailability
from juice_lyrics.services.download_queue import (
    QueueBatchAddItemStatus,
    add_batch_to_download_queue,
    plan_queue_batch_additions,
)
from juice_lyrics.services.owned_songs import OwnedSongs


def _song(song_id, title="Forever", era="DRFL"):
    return CatalogueSearchResult(
        song_id, song_id, title, "unreleased", era, "3:20", (), (),
        f"Compilation/{era}/{title}.mp3", LyricAvailability.NONE, True,
    )


@pytest.fixture
def library(tmp_path, monkeypatch):
    root = tmp_path / "music"
    root.mkdir()
    monkeypatch.setattr(state, "STATE_FILE", tmp_path / "state.json")
    records = {}

    def add(name, song_id=None, content=b"audio"):
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(content)
        if song_id is not None:
            records[name] = {"song_id": song_id, "api_name": "x", "sha256": state.sha256_file(path)}
            state.STATE_FILE.write_text(json.dumps({"files": records}))
        return path

    add.settings, add.jobs = Settings(music_dir=root), tmp_path / "jobs.json"
    return add


def _plan(library, *songs):
    return plan_queue_batch_additions(library.settings, songs, jobs_path=library.jobs)


def _names(result):
    return [item.planned and item.planned.item.destination.name for item in result.plan.items]


@pytest.mark.parametrize("name", ["Forever.mp3", "Sorted/Forever.mp3", "forever.mp3", "Forever (Prod. X).mp3"])
def test_one_file_only_counts_for_its_own_song(library, name):
    path = library(name, 1)
    assert OwnedSongs(library.settings).find((_song(1), _song(2))) == {"1": path}
    mine, other = _plan(library, _song(1), _song(2)).plan.items
    assert mine.status is QueueBatchAddItemStatus.ALREADY_DOWNLOADED
    assert other.status is QueueBatchAddItemStatus.ELIGIBLE


def test_the_missing_song_gets_its_own_file_name(library):
    library("Forever.mp3", 1)
    result = _plan(library, _song(2), _song(3), _song(4, era=""))
    assert _names(result) == ["Forever (DRFL).mp3", "Forever (3).mp3", "Forever (4).mp3"]
    # Nothing is in the way any more when it is really downloaded.
    added = add_batch_to_download_queue(result.plan, jobs_path=library.jobs)
    assert added.added_count == 3
    assert [find_duplicate(entry.item) for entry in JobStore(library.jobs).list()[0].items] == [None] * 3
    again = _plan(library, _song(2)).plan.items[0]
    assert again.status is QueueBatchAddItemStatus.ALREADY_QUEUED


@pytest.mark.parametrize("era", ["DRFL", "GB&GR", "HIH 999", "jw 999", "JW3", "OUT", "POST", "a/b"])
def test_both_songs_are_owned_once_both_are_there(library, era):
    first = library("Forever.mp3", 1)
    name = _names(_plan(library, _song(2, era=era)))[0]
    second = library(name, 2, b"other audio")
    owned = OwnedSongs(library.settings)
    assert owned.find((_song(1), _song(2, era=era), _song(3))) == {"1": first, "2": second}
    first.unlink()
    assert OwnedSongs(library.settings).find((_song(1), _song(2, era=era))) == {"2": second}


def test_names_that_only_differ_in_capitals_do_not_share_a_file(library):
    library("Go.mp3", 1)
    assert _names(_plan(library, _song(2, "GO"))) == ["GO (DRFL).mp3"]
    # The same for two songs that are added together.
    assert _names(_plan(library, _song(5, "Wake Up"), _song(6, "Wake up"))) == ["Wake Up.mp3", "Wake up (DRFL).mp3"]


def test_an_unknown_or_replaced_file_still_counts(library):
    path = library("Forever.mp3")
    assert OwnedSongs(library.settings).find((_song(2),)) == {"2": path}
    library("Forever.mp3", 1)
    path.write_bytes(b"another recording now")  # The record is about the old file.
    assert OwnedSongs(library.settings).find((_song(2),)) == {"2": path}
