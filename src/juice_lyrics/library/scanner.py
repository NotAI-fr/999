from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .media import is_supported_audio


def walk_music(root: Path) -> Iterator[Path]:
    """Every file beneath the music folder, except in hidden folders.

    Deleted songs live on in hidden folders such as Syncthing's ``.stversions`` or
    ``.Trash-1000``. Those are not part of the library.
    """

    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        yield from (Path(folder, name) for name in names)


def find_audio_files(target: Path | Any) -> list[Path]:
    """Find supported local audio recursively beneath the configured root."""

    if hasattr(target, "music_dir"):
        music_dir = Path(target.music_dir)
    else:
        music_dir = Path(target)
    if not music_dir.is_dir():
        raise RuntimeError(f"Music directory does not exist: {music_dir}")
    return sorted(
        (path for path in walk_music(music_dir) if path.is_file() and is_supported_audio(path)),
        key=lambda path: str(path).casefold(),
    )


def find_mp3s(target: Path | Any) -> list[Path]:
    """Backward-compatible name for the MP3, FLAC, and M4A library scanner."""

    return find_audio_files(target)
