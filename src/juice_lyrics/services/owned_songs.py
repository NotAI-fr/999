"""Tell which catalogue songs are already in the music folder."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from ..acquisition.duplicates import _normalize_title, find_duplicate, scan_library_files
from ..acquisition.resolver import ResourceResolutionError, resolve_resource
from ..acquisition.same_title import KnownSongs
from ..config.settings import Settings
from .catalogue import CatalogueSearchResult
from .download_queue import _selection_resource


class OwnedSongs:
    """One look at the music folder, for checking many songs quickly.

    A song counts as owned exactly when adding it to Downloads would skip it.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._folder = Path(settings.music_dir).expanduser()
        self._known = KnownSongs(self._folder)
        self._files: dict[str, list[Path]] = defaultdict(list)
        for path in scan_library_files(self._folder):
            for key in {path.name.casefold(), _normalize_title(path.stem)}:
                self._files[key].append(path)

    def file_for(self, song: CatalogueSearchResult) -> Path | None:
        if not song.media_path or not song.title:
            return None
        try:
            item = resolve_resource(
                _selection_resource(song), destination_dir=self._folder, api_base=self._settings.api_base
            )
        except (ResourceResolutionError, TypeError, ValueError):
            return None
        keys = {item.destination.name.casefold(), _normalize_title(item.title)}
        candidates = dict.fromkeys(path for key in keys for path in self._files.get(key, ()))
        if not candidates:
            return None
        match = find_duplicate(item, search_dir=self._folder, files=tuple(candidates), known=self._known)
        return match.path if match is not None else None

    def find(self, songs: Iterable[CatalogueSearchResult]) -> dict[str, Path]:
        """The files of the songs that are owned, by song id."""

        found = {str(song.song_id): self.file_for(song) for song in songs if song.song_id is not None}
        return {song_id: path for song_id, path in found.items() if path is not None}
