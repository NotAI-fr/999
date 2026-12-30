"""What 999 shows about a song, the same way in every screen."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from rich.table import Table
from rich.text import Text

from ..services.catalogue import CatalogueSearchResult, LyricAvailability, SongDetails

Fields = Sequence[tuple[str, str | None]]
_LYRICS_KIND = {
    LyricAvailability.SYNCED: "Synced",
    LyricAvailability.PLAIN: "Plain, without timing",
    LyricAvailability.NONE: "None",
}
# Only in the Song info window: long, and rarely what someone is looking for.
_LONG_FACTS = {"Instrumental", "Originals", "File names"}


def basic_fields(song: CatalogueSearchResult | SongDetails) -> list[tuple[str, str | None]]:
    return [
        ("Also called", ", ".join(song.alternate_titles)),
        ("Era", song.era),
        ("Category", song.category),
        ("Length", song.length),
    ]


def main_fields(song: CatalogueSearchResult | SongDetails) -> list[tuple[str, str | None]]:
    return [
        ("Artists", ", ".join(song.artists)),
        ("Producers", ", ".join(song.producers)),
        ("Album", song.album),
        ("Lyrics", _LYRICS_KIND[song.lyrics]),
        *((label, value) for label, value in song.facts if label not in _LONG_FACTS),
    ]


def long_fields(song: CatalogueSearchResult | SongDetails) -> list[tuple[str, str | None]]:
    return [(label, value) for label, value in song.facts if label in _LONG_FACTS]


def fields_table(fields: Iterable[tuple[str, Any]], faint: str) -> Table:
    """The fields that have a value, with their names in front."""

    table = Table.grid(padding=(0, 2, 0, 0))
    table.add_column(width=13, style=faint)
    table.add_column(ratio=1, overflow="fold")
    for label, value in fields:
        if value:
            table.add_row(label, Text(value))
    return table
