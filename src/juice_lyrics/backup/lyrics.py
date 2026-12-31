"""Small backups: the old lyrics of a song instead of a copy of the whole file.

``Song.mp3`` is kept as ``Song.mp3.lyrics.json`` (the lyrics inside the file) and
``Song.lrc`` as it was. Putting them back only changes the lyrics, so tags the user
edited since then stay.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from mutagen.flac import FLAC
from mutagen.id3 import SYLT, USLT, Encoding
from mutagen.mp4 import MP4

from ..library.media import is_flac, is_m4a
from ..library.sound import sound_hash
from ..lyrics.engine import DESCRIPTION, LANGUAGE, _remove_managed, _save, load_id3
from ..lyrics.sidecar import sidecar_lrc_path

LYRICS_SUFFIX = ".lyrics.json"


def read_embedded(path: Path) -> dict[str, Any]:
    """The lyrics that 999 would replace inside this file."""

    if is_flac(path):
        return {"text": [str(value) for value in FLAC(path).get("lyrics", [])]}
    if is_m4a(path):
        return {"text": [str(value) for value in MP4(path).get("\xa9lyr", [])]}
    tag = load_id3(path)
    mine = [frame for kind in ("SYLT", "USLT") for frame in tag.getall(kind) if getattr(frame, "desc", "") == DESCRIPTION]
    return {
        "synced": [[str(text), int(ms)] for frame in mine if frame.FrameID == "SYLT" for text, ms in frame.text],
        "text": [str(frame.text) for frame in mine if frame.FrameID == "USLT"],
    }


def _write_embedded(path: Path, lyrics: dict[str, Any]) -> None:
    text = [str(value) for value in lyrics.get("text", ())]
    if is_flac(path) or is_m4a(path):
        audio, key = (FLAC(path), "LYRICS") if is_flac(path) else (MP4(path), "\xa9lyr")
        if text:
            if audio.tags is None:
                audio.add_tags()
            audio[key] = text
        elif audio.tags is not None and key in audio:
            del audio[key]
        audio.save()
        return
    tag = load_id3(path)
    _remove_managed(tag)
    synced = [(str(line), int(ms)) for line, ms in lyrics.get("synced", ())]
    if synced:
        tag.add(SYLT(encoding=Encoding.UTF8, lang=LANGUAGE, format=2, type=1, desc=DESCRIPTION, text=synced))
    for value in text:
        tag.add(USLT(encoding=Encoding.UTF8, lang=LANGUAGE, desc=DESCRIPTION, text=value))
    _save(tag, path)


def _saved_path(path: Path, root: Path, base: Path) -> Path:
    relative = path.relative_to(base)
    return root / relative.with_name(relative.name + LYRICS_SUFFIX)


def save_lyrics(path: Path, root: Path, base: Path) -> Path:
    """Keep the lyrics of ``path`` in ``root``. Call this before they change."""

    saved = _saved_path(path, root, base)
    content = {"version": 1, "sound": sound_hash(path), "embedded": read_embedded(path)}
    saved.parent.mkdir(parents=True, exist_ok=True)
    sidecar = sidecar_lrc_path(path)
    if sidecar.is_file():
        shutil.copy2(sidecar, root / sidecar.relative_to(base))
    saved.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    return saved


def forget_lyrics(path: Path, root: Path, base: Path) -> None:
    """Drop what ``save_lyrics`` kept, because the song did not change after all."""

    _saved_path(path, root, base).unlink(missing_ok=True)
    (root / sidecar_lrc_path(path).relative_to(base)).unlink(missing_ok=True)


def discard_copy(copy: Path, root: Path, *, with_root: bool = False) -> None:
    """Remove a full copy that is no longer needed, and folders it leaves empty."""

    try:
        copy.unlink(missing_ok=True)
        folder = copy.parent
        while root in folder.parents or (with_root and folder == root):
            folder.rmdir()
            folder = folder.parent
    except OSError:
        pass  # Not empty, or read-only. The song itself is fine.


def saved_lyrics(root: Path) -> tuple[Path, ...]:
    return tuple(path for path in root.rglob("*" + LYRICS_SUFFIX) if path.is_file())


def restore_lyrics(saved: Path, root: Path, base: Path, undo: Path) -> bool:
    """Put old lyrics back. False when the song is gone or its sound was changed.

    The lyrics it has now are kept in ``undo`` first.
    """

    relative = saved.relative_to(root)
    path = base / relative.with_name(relative.name.removesuffix(LYRICS_SUFFIX))
    content = json.loads(saved.read_text(encoding="utf-8"))
    if not path.is_file() or sound_hash(path) != content["sound"]:
        return False
    embedded = content["embedded"]
    save_lyrics(path, undo, base)
    if read_embedded(path) != embedded:
        copy = undo / relative.with_name(path.name)
        shutil.copy2(path, copy)
        try:
            _write_embedded(path, embedded)
            if read_embedded(path) != embedded:
                raise RuntimeError(f"The lyrics of {path.name} could not be put back.")
        except Exception:
            replace_file(copy, path)
            copy.unlink()
            raise
        copy.unlink()
    old = root / sidecar_lrc_path(relative.with_name(path.name))
    if old.is_file():
        replace_file(old, sidecar_lrc_path(path))
    return True


def replace_file(source: Path, destination: Path) -> None:
    """Copy ``source`` over ``destination`` in one step."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".restore", dir=destination.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
