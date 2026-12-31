"""Keep different songs with the same title apart, by the site's song ID.

The site has a few titles, such as "Forever", that belong to two or three different
songs, often with the same file name too. ``state.json`` says which song a file is.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from functools import cached_property
from pathlib import Path
from typing import Any

from .. import state
from ..library.sound import sound_hash
from .models import AcquisitionItem


def _site_id(value: object) -> str | None:
    """A song ID of the site. Session media and manual entries have other identifiers."""

    text = str(value)
    return text if text.isdecimal() else None


class KnownSongs:
    """Which song each file in the music folder is, as far as 999 knows."""

    def __init__(self, root: Path, state_file: Path | None = None) -> None:
        self._root = Path(root)
        self._state_file = state_file or state.STATE_FILE

    @cached_property
    def _records(self) -> Mapping[str, Any]:
        return state.read_state_file(self._state_file).get("files", {})

    @cached_property
    def _checksum(self) -> Any:
        from ..services.hash_cache import HashCache

        return HashCache()  # Never saved here, because that would drop the other songs.

    def is_other_song(self, path: Path, identifier: str) -> bool:
        """Whether this file certainly is another song than ``identifier``."""

        wanted = _site_id(identifier)
        if wanted is None:
            return False
        try:
            reference = str(path.relative_to(self._root))
        except ValueError:
            reference = str(path)
        record = self._records.get(reference)
        song_id = _site_id(record.get("song_id")) if isinstance(record, dict) else None
        return song_id is not None and song_id != wanted and self._still_describes(record, path)

    def _still_describes(self, record: Mapping[str, Any], path: Path) -> bool:
        """The record is about this file, and not about an older one with its name."""

        from ..services.song_memory import known_sound

        try:
            if self._checksum(path) == record.get("sha256"):
                return True
            sound = known_sound(record)  # Still the same after the tags were edited.
            return sound is not None and sound_hash(path) == sound
        except OSError:
            return False


def with_own_name(item: AcquisitionItem, taken: Mapping[Path, str | None], known: KnownSongs) -> AcquisitionItem:
    """Give a song another file name when a different song has its name already.

    ``taken`` has the files that are on their way, with the song each one is. Names
    that only differ in capitals count as the same, as they do on Android.
    """

    wanted = _site_id(item.identifier)
    if wanted is None:
        return item
    folder = item.destination.parent
    coming = {path.name.casefold(): song for path, song in taken.items() if path.parent == folder}
    try:
        present = {path.name.casefold(): path for path in folder.iterdir()}
    except OSError:
        present = {}

    name = item.destination.name.casefold()
    other_is_coming = _site_id(coming.get(name)) not in {None, wanted}
    if not other_is_coming and not (name in present and known.is_other_song(present[name], wanted)):
        return item
    era = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|()\[\]]', " ", item.metadata.get("era", ""))
    era = " ".join(era.split())
    for note in filter(None, (era, wanted, f"{era} {wanted}".strip())):
        path = item.destination.with_stem(f"{item.destination.stem} ({note})")
        if path.name.casefold() not in coming and path.name.casefold() not in present:
            return replace(item, destination=path)
    return item
