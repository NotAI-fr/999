from __future__ import annotations

from types import SimpleNamespace

from pathlib import Path

from mutagen.id3 import ID3, SYLT

from juice_lyrics import cli_lyrics_updates
from juice_lyrics.lyrics.engine import DESCRIPTION, parse_synced_lyrics
from juice_lyrics.lyrics.word_timing import is_word_timed, site_synced_lines, to_line_synced
from juice_lyrics.services.lyrics_updates import (
    LyricsUpdate,
    LyricsUpdateKind,
    LyricsUpdateReport,
    compare_track,
)

OLD_SYNCED = [("I still see your shadows", 1000), ("in my room", 2500)]
OLD_LRC = "[ar:Juice WRLD]\n[ti:Song]\n\n[00:01.00] I still see your shadows\n[00:02.50] in my room\n"


def _mp3(path: Path, synced=OLD_SYNCED, plain: str | None = None, lrc: str | None = OLD_LRC) -> Path:
    from mutagen.id3 import USLT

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


def _record(synced: str, lyrics: str = "") -> dict:
    return {"id": 7, "name": "Song", "synced_lyrics": synced, "lyrics": lyrics}

# The notation the site uses: a line stamp, then one before every word.
WORD_SYNCED = (
    "[00:01.00] <0:01.00>I <0:01.30>still <0:01.60>see <0:01.90>your <0:02.10>shadows\n"
    "[00:02.50] <0:02.50>in <0:02.80>my <0:03.00>room"
)


def test_detects_inline_word_stamps_and_reduces_them_to_lines():
    lines = parse_synced_lyrics(WORD_SYNCED)
    assert is_word_timed(lines)
    assert to_line_synced(lines) == (("I still see your shadows", 1000), ("in my room", 2500))
    assert not is_word_timed(parse_synced_lyrics(OLD_LRC))


def test_one_word_per_line_is_word_timed_but_cannot_be_rebuilt():
    lines = [(f"word{i}", i * 300) for i in range(60)]
    assert is_word_timed(lines)
    assert to_line_synced(lines) is None
    assert site_synced_lines(lines) == ()
    assert site_synced_lines(lines, "word") == tuple(lines)


def test_line_synced_lrc_is_kept_and_word_timing_only_offered(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    before = song.with_suffix(".lrc").read_text(encoding="utf-8")
    kind, details = compare_track(song, _record(synced=WORD_SYNCED))
    assert kind is LyricsUpdateKind.WORD_TIMED
    assert kind.actionable and not kind.preselected
    assert details["lrc_changed"] and not details["embedded_changed"]
    assert song.with_suffix(".lrc").read_text(encoding="utf-8") == before


def test_real_corrections_in_word_lyrics_are_written_line_by_line(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    kind, details = compare_track(song, _record(synced=WORD_SYNCED.replace("shadows", "shadow")))
    assert kind is LyricsUpdateKind.CHANGED and kind.preselected
    assert details["synced"][0] == ("I still see your shadow", 1000)
    assert not is_word_timed(details["synced"])


def test_word_mode_opt_in_writes_word_timing(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    kind, details = compare_track(song, _record(synced=WORD_SYNCED), "word")
    assert kind is LyricsUpdateKind.CHANGED
    assert is_word_timed(details["synced"])


def test_word_timed_lrc_on_disk_is_offered_back_as_line_timing(tmp_path):
    song = _mp3(tmp_path / "Song.mp3", lrc="[00:01.00] <0:01.00>I <0:01.30>still <0:01.60>see <0:01.90>your <0:02.10>shadows\n[00:02.50] <0:02.50>in <0:02.80>my <0:03.00>room\n")
    kind, details = compare_track(song, _record(synced=WORD_SYNCED))
    assert kind.preselected
    assert details["replaces_word_timing"]
    assert details["diff"] == ()


def test_plain_file_gets_line_synced_lyrics_from_word_site(tmp_path):
    song = _mp3(tmp_path / "Song.mp3", synced=None, plain="I still see your shadows\nin my room", lrc=None)
    kind, details = compare_track(song, _record(synced=WORD_SYNCED))
    assert kind is LyricsUpdateKind.SYNCED
    assert not is_word_timed(details["synced"])


def _update(tmp_path, kind):
    return LyricsUpdate(path=tmp_path / "a.mp3", reference="a.mp3", title=kind.value, song_id="1", kind=kind)


def test_cli_skips_word_updates_unless_asked(tmp_path, monkeypatch, capsys):
    updates = (_update(tmp_path, LyricsUpdateKind.CHANGED), _update(tmp_path, LyricsUpdateKind.WORD_TIMED))
    report = LyricsUpdateReport(updates, 2, 0, 1, "per-song")
    monkeypatch.setattr(cli_lyrics_updates, "check_lyrics_updates", lambda *a, **k: report)
    applied = []

    def apply(settings, chosen, **kwargs):
        applied.append([u.kind for u in chosen])
        return SimpleNamespace(items=(), updated=0, failed=0, backup_path=None, warnings=())

    monkeypatch.setattr(cli_lyrics_updates, "apply_lyrics_updates", apply)
    base = dict(diff=False, only=[], apply=True, yes=True, skipped=False)
    cli_lyrics_updates.command_lyrics_updates(SimpleNamespace(**base, word=False), None, False)
    assert "Add --word" in capsys.readouterr().out
    cli_lyrics_updates.command_lyrics_updates(SimpleNamespace(**base, word=True), None, False)
    assert applied == [[LyricsUpdateKind.CHANGED], [LyricsUpdateKind.CHANGED, LyricsUpdateKind.WORD_TIMED]]


def test_word_update_leaves_embedded_sylt_alone(tmp_path):
    song = _mp3(tmp_path / "Song.mp3")
    _, details = compare_track(song, _record(synced=WORD_SYNCED))
    assert not details["embedded_changed"]
    frames = [f for f in ID3(song).getall("SYLT") if f.desc == DESCRIPTION]
    assert not is_word_timed([text for text, _ in frames[0].text])
