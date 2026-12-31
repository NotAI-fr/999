"""A checksum of the sound in a file, without its tags.

Editing tags, adding lyrics or a cover, and renaming all leave the sound as it is,
so an equal checksum proves that it is still the same recording. A cut or a new
encoding changes it.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from .media import is_flac, is_m4a

_CHUNK = 1024 * 1024
Part = tuple[int, int]  # start, end


def sound_hash(path: Path) -> str | None:
    """The checksum, or None when the file does not look like its format."""

    path = Path(path)
    parts = _flac_parts if is_flac(path) else _m4a_parts if is_m4a(path) else _mp3_parts
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        found = False
        for start, end in parts(stream, size):
            stream.seek(start)
            while start < end and (chunk := stream.read(min(_CHUNK, end - start))):
                digest.update(chunk)
                start += len(chunk)
                found = True
    return digest.hexdigest() if found else None


def _at(stream: BinaryIO, start: int, count: int) -> bytes:
    if start < 0:
        return b""
    stream.seek(start)
    return stream.read(count)


def _mp3_parts(stream: BinaryIO, size: int) -> Iterator[Part]:
    start, end = 0, size
    while (head := _at(stream, start, 10))[:3] == b"ID3" and len(head) == 10:
        length = (head[6] & 127) << 21 | (head[7] & 127) << 14 | (head[8] & 127) << 7 | head[9] & 127
        start += 10 + length + (10 if head[5] & 0x10 else 0)
    padding = _at(stream, start, 64 * 1024)
    start += len(padding) - len(padding.lstrip(b"\0"))
    first = _at(stream, start, 2)
    if len(first) < 2 or first[0] != 0xFF or first[1] & 0xE0 != 0xE0:
        return
    while True:  # Tags at the end, in any order.
        if _at(stream, end - 128, 3) == b"TAG":
            end -= 128
        elif (foot := _at(stream, end - 32, 32))[:8] == b"APETAGEX":
            header = 32 if int.from_bytes(foot[20:24], "little") & 0x80000000 else 0
            end -= max(32, int.from_bytes(foot[12:16], "little")) + header
        elif (foot := _at(stream, end - 15, 15))[6:] == b"LYRICS200" and foot[:6].isdigit():
            end -= 15 + int(foot[:6])
        else:
            break
    if start < end:
        yield start, end


def _flac_parts(stream: BinaryIO, size: int) -> Iterator[Part]:
    if _at(stream, 0, 4) != b"fLaC":
        return
    start, last = 4, False
    while not last:
        head = _at(stream, start, 4)
        if len(head) < 4:
            return
        last = bool(head[0] & 0x80)
        start += 4 + int.from_bytes(head[1:], "big")
    if start < size:
        yield start, size


def _m4a_parts(stream: BinaryIO, size: int) -> Iterator[Part]:
    start = 0
    while len(head := _at(stream, start, 16)) >= 8:
        length, header = int.from_bytes(head[:4], "big"), 8
        if length == 1:
            length, header = int.from_bytes(head[8:16], "big"), 16
        elif length == 0:
            length = size - start
        if length < header:
            return
        if head[4:8] == b"mdat":
            yield start + header, min(size, start + length)
        start += length
