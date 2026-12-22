"""Remember audio checksums between runs so unchanged files are not re-read."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

from ..config.settings import CACHE_DIR
from ..state import file_fingerprint, sha256_file

HASH_CACHE_FILE = CACHE_DIR / "audio-hashes-v1.json"

# A file written this recently could change again without its timestamps moving,
# so its checksum is not remembered yet.
_SETTLE_SECONDS = 2.0


def _fingerprint(path: Path) -> list[int]:
    # The device number is left out: it can change on every boot.
    return list(file_fingerprint(path)[1:])


def forget_hashes(cache_file: Path | None = None) -> None:
    """Make the next scan read every file in full."""

    try:
        (cache_file or HASH_CACHE_FILE).unlink(missing_ok=True)
    except OSError:
        pass


class HashCache:
    """A ``sha256_file`` replacement that skips files whose size and times match.

    Losing or deleting the cache is harmless: files are simply read again.
    """

    def __init__(self, cache_file: Path | None = None) -> None:
        self._file = cache_file or HASH_CACHE_FILE
        try:
            stored = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        self._stored: dict[str, object] = stored if isinstance(stored, dict) else {}
        self._current: dict[str, object] = {}

    def __call__(self, path: Path) -> str:
        key = str(path)
        before = _fingerprint(path)
        entry = self._stored.get(key)
        if (
            isinstance(entry, dict)
            and entry.get("fingerprint") == before
            and isinstance(entry.get("sha256"), str)
        ):
            self._current[key] = entry
            return entry["sha256"]
        digest = sha256_file(path)
        changed_at = Path(path).stat().st_ctime
        if _fingerprint(path) == before and time.time() - changed_at > _SETTLE_SECONDS:
            self._current[key] = {"fingerprint": before, "sha256": digest}
        return digest

    def save(self) -> None:
        """Keep only the files seen in this scan; never fail a scan over the cache."""

        if self._current == self._stored:
            return
        temporary: str | None = None
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=self._file.parent, prefix=f".{self._file.name}.")
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(self._current, stream)
            os.replace(temporary, self._file)
        except (OSError, UnicodeError):
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
