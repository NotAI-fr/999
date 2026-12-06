from __future__ import annotations

from pathlib import Path

import pytest

from juice_lyrics.config.settings import Settings
from juice_lyrics.services.catalogue_identity import (
    IDENTITY_BY_FILENAME,
    IDENTITY_BY_TITLE,
    CatalogueIndex,
    load_catalogue_records,
    title_key,
)


def rec(song_id, name, path="", length="3:59", titles=None):
    return {"id": song_id, "name": name, "path": path, "length": length, "track_titles": titles or [name]}


CATALOGUE = [
    rec(96499, "Lucid Dreams", "Compilation/1. Released/GBGR/Lucid Dreams.mp3"),
    rec(94034, "lucid dreams (forget me)", "Compilation/1. Released/999/lucid dreams (forget me).mp3"),
    rec(94035, "Lucid Dreams (Remix)", "Compilation/Remixes/Lucid Dreams (Remix).mp3"),
    rec(94760, "24 Hours", "Compilation/2. Unreleased/24 Hours.mp3", "4:29", ["24 Hours", "Secure The Bag"]),
    rec(94054, "Black & White", "Compilation/1. Released/GBGR/Black & White.mp3", "3:07"),
    rec(94055, "Black & White (v1)", "Compilation/2. Unreleased/Black & White (v1).mp3", "3:20"),
    rec(94056, "Black & White (v2)", "", ""),  # unsurfaced: no media
    rec(95000, "Spanglish", "Compilation/2. Unreleased/Spanglish.mp3", "2:50", ["Spanglish", "Rich And Blind"]),
    rec(94065, "Rich and Blind", "Compilation/1. Released/GBGR/Rich and Blind.mp3", "3:48"),
    rec(1, "Twin", "Compilation/A/Twin.mp3", "2:00"),
    rec(2, "Twin", "Compilation/B/Twin.mp3", "3:00"),
]


@pytest.fixture()
def index():
    return CatalogueIndex(CATALOGUE)


def identify(index, name, duration, titles=()):
    return index.identify(Path("/music/x") / name, titles=titles, duration=duration, tolerance=3.0)


def test_hosted_filename_identifies_even_when_tags_were_edited(index):
    match = identify(index, "24 Hours.mp3", 270.4, titles=("Some Edited Tag Title",))
    assert match.song_id == "94760" and match.method == IDENTITY_BY_FILENAME
    assert identify(index, "lucid dreams (forget me).mp3", 239.0).song_id == "94034"
    assert identify(index, "LUCID DREAMS.mp3", None).song_id == "96499"


def test_hosted_filename_with_contradicting_duration_is_refused(index):
    # Longer than the site's recording, or less than half of it: not this song.
    assert identify(index, "24 Hours.mp3", 300.0) is None
    assert identify(index, "24 Hours.mp3", 100.0) is None


def test_file_trimmed_at_the_end_is_still_recognised(index):
    match = identify(index, "24 Hours.mp3", 200.0)  # site 4:29, outro cut
    assert match.song_id == "94760" and match.method == IDENTITY_BY_FILENAME
    # By title too, when the title names a single recording.
    assert identify(index, "Secure the Bag.mp3", 230.0).song_id == "94760"


def test_trimmed_file_never_picks_between_several_possible_recordings(index):
    # "Black & White" (3:07) and "Black & White (v1)" are different titles, but
    # the released title also matches nothing else; trimmed is fine there.
    assert identify(index, "x.mp3", 150.0, titles=("Black & White",)).song_id == "94054"
    # Lucid Dreams core title names two recordings: a short file stays unknown.
    assert identify(index, "x.mp3", 200.0, titles=("Lucid Dreams",)) is None


def test_duplicate_hosted_filenames_are_resolved_only_by_duration(index):
    assert identify(index, "Twin.mp3", 120.5).song_id == "1"
    assert identify(index, "Twin.mp3", 180.0).song_id == "2"
    # 150 s is longer than the 2:00 listing, so only a cut-short 3:00 fits.
    assert identify(index, "Twin.mp3", 150.0).song_id == "2"
    assert identify(index, "Twin.mp3", 100.0) is None  # both could be cut short
    assert identify(index, "Twin.mp3", None) is None


def test_renamed_file_matches_by_title_or_other_name_and_duration(index):
    match = identify(index, "Secure the Bag.mp3", 269.0)
    assert match.song_id == "94760" and match.method == IDENTITY_BY_TITLE
    assert identify(index, "01 - whatever.mp3", 187.0, titles=("Black & White",)).song_id == "94054"
    assert identify(index, "bw.mp3", 200.0, titles=("Black & White (v1)",)).song_id == "94055"


def test_title_matching_refuses_ambiguity_variants_versions_and_unknown_duration(index):
    # "Lucid Dreams" and "lucid dreams (forget me)" share a core title and length.
    assert identify(index, "My Lucid Dreams.mp3", 239.0, titles=("Lucid Dreams",)) is None
    # A remix is never the original, and the original is never the remix.
    assert identify(index, "x.mp3", 239.0, titles=("Lucid Dreams (Remix) [Live]",)) is None
    # Unsurfaced v2 has no media; never pick v1 or the release instead.
    assert identify(index, "x.mp3", 187.0, titles=("Black & White (v2)",)) is None
    # Title evidence always needs a duration.
    assert identify(index, "Secure the Bag.mp3", None) is None
    # "Rich And Blind" is also another name of Spanglish; length tells them apart.
    assert identify(index, "x.mp3", 228.0, titles=("Rich And Blind",)).song_id == "94065"


def test_title_key_normalises_names():
    assert title_key("Hate Me (with Ellie Goulding)") == "hate me"
    assert title_key("Black & White [v2]") == "black and white"
    assert title_key("Don’t Care") == "dont care"


def test_load_catalogue_records_walks_pages_and_tolerates_late_failures():
    calls = []

    def fetch(settings, query, *, page, page_size, refresh):
        calls.append(page)
        if page == 3:
            raise RuntimeError("offline")
        return {"count": 250, "next": "more", "results": [{"id": page}]}

    records, requests = load_catalogue_records(Settings(), page_fetcher=fetch)
    assert calls == [1, 2, 3] and requests == 2 and [r["id"] for r in records] == [1, 2]

    def broken(*args, **kwargs):
        raise RuntimeError("offline")

    with pytest.raises(RuntimeError):
        load_catalogue_records(Settings(), page_fetcher=broken)


def test_song_listed_twice_with_identical_lyrics_counts_as_one():
    same = {"lyrics": "words", "synced_lyrics": "[00:01.00] words"}
    index = CatalogueIndex([
        dict(rec(96502, "Armed and Dangerous", "Compilation/Singles/Armed And Dangerous.mp3", "2:50"), **same),
        dict(rec(94059, "Armed and Dangerous", "Compilation/GBGR/Armed And Dangerous.mp3", "2:50"), **same),
        dict(rec(1, "Lean Wit Me", "Compilation/Singles/Lean Wit Me.mp3", "2:55"), lyrics="a", synced_lyrics=""),
        dict(rec(2, "Lean Wit Me", "Compilation/GBGR/Lean Wit Me.mp3", "2:55"), lyrics="b", synced_lyrics=""),
    ])
    assert identify(index, "Armed And Dangerous.mp3", 170.0).song_id == "94059"
    assert identify(index, "renamed.mp3", 170.0, titles=("Armed and Dangerous",)).song_id == "94059"
    # Different lyrics: still refused.
    assert identify(index, "Lean Wit Me.mp3", 175.0) is None


def test_explain_says_why_a_file_was_not_recognised(index):
    def why(name, duration, titles=()):
        return index.explain(Path("/m") / name, titles=titles, duration=duration, tolerance=3.0)

    assert "different length" in why("24 Hours.mp3", 300.0)
    assert "share this file name" in why("Twin.mp3", 100.0)
    assert "no site song has this file name, title or other name" in why("Purple Potion.mp3", 100.0)
    assert "no length match" in why("Secure the Bag.mp3", 100.0)
    assert "more than one site song" in why("x.mp3", 239.0, ("Lucid Dreams",))
    assert "could not be read" in why("x.mp3", None)


def test_session_edit_is_recognised_through_its_hosted_file():
    from juice_lyrics.services.catalogue_identity import identify_session_edit
    from juice_lyrics.services.session_media import SessionAsset, SessionAssetKind

    lyrics = {"lyrics": "", "synced_lyrics": "[00:01.00] words"}
    index = CatalogueIndex([
        dict(rec(5, "Bout That", "Compilation/Bout That.mp3", "2:00"), era={"name": "JUTE"}, **lyrics),
        dict(rec(6, "Bout That", "", ""), era={"name": "JUTE"}, category="recording_session"),
        dict(rec(7, "Bout That", "Compilation/Other/Bout That.mp3", "3:00"), era={"name": "DRFL"}, **lyrics),
    ])
    assets = [
        SessionAsset(SessionAssetKind.EDIT, "Bout That [Session Edit].mp3",
                     "Session Edits/1. JUICED UP THE EP (Sessions)/Bout That [Session Edit].mp3", 1,
                     "1. JUICED UP THE EP (Sessions)"),
    ]
    eras = {"JUTE": "JUICED UP THE EP", "DRFL": "Death Race For Love"}
    match = identify_session_edit(index, Path("/m/Bout That [Session Edit].mp3"), assets, eras)
    assert match.song_id == "5" and match.method == "session edit"
    assert identify_session_edit(index, Path("/m/Other [Session Edit].mp3"), assets, eras) is None
