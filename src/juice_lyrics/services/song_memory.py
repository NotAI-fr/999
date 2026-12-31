"""Remember which song a file is by its sound, and which lyrics are the user's own.

Every record in ``state.json`` belongs to the exact bytes of one file, so editing a
tag used to make 999 forget the song. ``sound`` in a record ties the checksum of the
sound alone to the site's song. A file with the same sound is the same recording,
wherever it is now and whatever its tags say. It carries over the song and also a
choice the user made by hand. A file with another sound never inherits anything.

``lyrics_sha256`` is what the lyrics in the ``.lrc`` file looked like when they came
from the site. When they differ now, the user changed them.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config.settings import STATE_FILE, Settings
from ..library.matching import parse_length
from ..library.sound import sound_hash
from ..lyrics.engine import parse_synced_lyrics
from ..lyrics.sidecar import sidecar_lrc_path
from ..state import read_state_file, resolve_state_entry, sha256_file, write_state_file
from .library_status import LibraryMatchStatus, LibrarySnapshot, LibraryTrack
from .manual_identity import IDENTITY_LOCK_FIELD, IDENTITY_SOURCE_FIELD, is_identity_locked

SOUND_FIELD = "sound"
LYRICS_FIELD = "lyrics_sha256"
# The site shows whole seconds.
_ROUNDING_SECONDS = 1.0


class Stopped(BaseException):
    """999 is closing. Passes the ``except Exception`` blocks that make work carry on."""


def sound_note(path: Path, song_id: Any, file_hash: str) -> dict[str, Any] | None:
    """What to keep in a record so its song is known again by its sound."""

    try:
        sound = sound_hash(path)
    except OSError:
        return None
    return {"sha256": sound, "song_id": song_id, "file": file_hash} if sound else None


def _known_sound(entry: object) -> str | None:
    """The sound of the song in this record. A note about another song does not count."""

    if not isinstance(entry, Mapping) or entry.get("song_id") is None or not entry.get("api_name"):
        return None
    note = entry.get(SOUND_FIELD)
    if not isinstance(note, Mapping) or str(note.get("song_id")) != str(entry["song_id"]):
        return None
    sound = note.get("sha256")
    return sound if isinstance(sound, str) and sound else None


def _songs_by_sound(files: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """One record per sound. Records that disagree about the song are left out."""

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for entry in files.values():
        if sound := _known_sound(entry):
            groups.setdefault(sound, []).append(entry)
    songs = {}
    for sound, entries in groups.items():
        # What the user chose by hand counts more than what 999 worked out.
        entries = [entry for entry in entries if is_identity_locked(entry)] or entries
        if len({str(entry["song_id"]) for entry in entries}) == 1:
            songs[sound] = entries[0]
    return songs


def _lacks_sound(files: Mapping[str, Any], track: LibraryTrack) -> bool:
    entry = files.get(str(track.relative_path))
    if (
        track.match_status is not LibraryMatchStatus.MATCHED
        or not isinstance(entry, Mapping)
        or entry.get("song_id") is None
        or entry.get("sha256") != track.content_sha256
    ):
        return False
    note = entry.get(SOUND_FIELD)
    return _known_sound(entry) is None or not isinstance(note, Mapping) or note.get("file") != entry["sha256"]


def needs_recognising(settings: Settings, snapshot: LibrarySnapshot, state_file: Path = STATE_FILE) -> bool:
    """Whether songs were added or edited, or are not remembered by their sound yet."""

    from .library_index_sync import unknown_check_due

    files = read_state_file(state_file).get("files", {})
    if not isinstance(files, dict):
        return False
    return any(
        unknown_check_due(files.get(str(track.relative_path)), track, settings)
        if track.match_status is LibraryMatchStatus.UNMATCHED else _lacks_sound(files, track)
        for track in snapshot.tracks
    )


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def recognise_by_sound(
    snapshot: LibrarySnapshot,
    *,
    state_file: Path = STATE_FILE,
    state_reader: Callable[[Path], dict[str, Any]] = read_state_file,
    state_writer: Callable[[Path, Mapping[str, Any]], None] = write_state_file,
    hasher: Callable[[Path], str] = sha256_file,
    stopped: Callable[[], bool] = lambda: False,
) -> tuple[int, bool]:
    """Give edited and renamed files their song back. Works without the site.

    Returns how many were recognised, and whether the records changed.
    """

    before = _bytes(Path(state_file))
    if before is None:
        return 0, False
    state = state_reader(Path(state_file))
    files = state.get("files")
    if not isinstance(files, dict):
        return 0, False
    songs = _songs_by_sound(files)
    recognised, changed = 0, False
    for track in snapshot.tracks:
        if stopped():
            raise Stopped
        reference = str(track.relative_path)
        unknown = track.match_status is LibraryMatchStatus.UNMATCHED
        if not (songs if unknown else _lacks_sound(files, track)):
            continue
        try:
            sound = sound_hash(track.path)
            file_hash = (track.content_sha256 or hasher(track.path)) if sound else None
        except OSError:
            continue
        if sound is None or file_hash is None:
            continue
        entry = files.get(reference)
        if unknown:
            song = songs.get(sound)
            if song is None:
                continue
            same_file = isinstance(entry, Mapping) and _known_sound(entry) == sound
            entry = dict(entry) if same_file else {}
            for field in (IDENTITY_SOURCE_FIELD, IDENTITY_LOCK_FIELD):
                entry.pop(field, None)
                if field in song:
                    entry[field] = song[field]
            entry.update({
                "sha256": file_hash, "song_id": song["song_id"], "api_name": song["api_name"],
                "updated": datetime.now(timezone.utc).isoformat(),
            })
            # The .lrc file usually moves along, so what it should contain does too.
            if LYRICS_FIELD in song:
                entry.setdefault(LYRICS_FIELD, song[LYRICS_FIELD])
            recognised += 1
        else:
            entry = dict(entry)
        entry[SOUND_FIELD] = {"sha256": sound, "song_id": entry["song_id"], "file": file_hash}
        files[reference] = entry
        changed = True
    if not changed:
        return 0, False
    if _bytes(Path(state_file)) != before:
        raise RuntimeError("Library state changed while songs were recognised; try again.")
    state_writer(Path(state_file), state)
    return recognised, True


# -- the user's own lyrics -----------------------------------------------------


def lyrics_hash(path: Path) -> str | None:
    """A checksum of the timed lines beside a song. Headers and spacing don't count."""

    try:
        lines = parse_synced_lyrics(sidecar_lrc_path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None
    if not lines:
        return None
    text = "\n".join(f"{int(round(ms / 10))} {line.strip()}" for line, ms in lines)
    return hashlib.sha256(text.encode()).hexdigest()


def own_lyrics(
    path: Path,
    record: Mapping[str, Any],
    entry: Mapping[str, Any] | None,
    *,
    duration: float | None,
    tolerance: float,
) -> str | None:
    """Why the lyrics on disk look like the user's own version, or None.

    An edit from before 999 kept ``lyrics_sha256`` only shows when the song also
    has another length than on the site.
    """

    now = lyrics_hash(path)
    saved = entry.get(LYRICS_FIELD) if isinstance(entry, Mapping) else None
    if now is not None and isinstance(saved, str) and saved != now:
        return "edited"
    length = parse_length(str(record.get("length") or ""))
    if duration is not None and length and abs(duration - length) > tolerance + _ROUNDING_SECONDS:
        return "length"
    return None


def remember_site_lyrics(
    settings: Settings, paths: Iterable[Path], state_file: Path = STATE_FILE
) -> bool:
    """Note that these .lrc files are the same as on the site now, so later edits show."""

    before = _bytes(Path(state_file))
    if before is None:
        return False
    state = read_state_file(Path(state_file))
    files = state.get("files")
    if not isinstance(files, dict):
        return False
    changed = False
    for path in paths:
        try:
            _, entry = resolve_state_entry(files, Path(path).relative_to(settings.music_dir))
        except ValueError:
            continue
        now = lyrics_hash(path)
        if entry is not None and now is not None and entry.get(LYRICS_FIELD) != now:
            entry[LYRICS_FIELD] = now
            changed = True
    if not changed or _bytes(Path(state_file)) != before:
        return False  # Someone else wrote the records. The next check tries again.
    write_state_file(Path(state_file), state)
    return True
