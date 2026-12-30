"""Join a song with the site's separate entry for its recording session.

The site lists a song once as ``released``/``unreleased``/``unsurfaced`` and
often a second time as ``recording_session``, without audio or length. Showing
both looks like a duplicate. Nothing on the site links the two, so they are
only joined when their names are equal and there is one possible pair.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

from .catalogue import CatalogueSearchResult

RECORDING_SESSION = "recording_session"


def is_session(result: CatalogueSearchResult) -> bool:
    return result.category == RECORDING_SESSION


def _name(result: CatalogueSearchResult) -> str:
    return " ".join((result.title or "").replace("’", "'").casefold().split())


def join_sessions(
    results: Sequence[CatalogueSearchResult],
    *,
    others: Sequence[CatalogueSearchResult] = (),
    complete: bool = False,
) -> tuple[CatalogueSearchResult, ...]:
    """Give songs their recording session and drop the rows that were joined.

    ``others`` are sessions that are not in the list themselves, because it is
    filtered. ``complete`` says that ``results`` holds every entry with these
    names; only then is a pair from two different eras certain enough.
    """

    songs: dict[str, list[CatalogueSearchResult]] = defaultdict(list)
    sessions: dict[str, dict[object, CatalogueSearchResult]] = defaultdict(dict)
    for result in results:
        if name := _name(result):
            if is_session(result):
                sessions[name][result.song_id] = result
            else:
                songs[name].append(result)
    for result in others:
        if name := _name(result):
            sessions[name][result.song_id] = result

    joined: dict[int, CatalogueSearchResult] = {}
    gone: set[int] = set()
    for name, named_sessions in sessions.items():
        found = tuple(named_sessions.values())
        for session in found:
            rivals = [other for other in found if other.era == session.era]
            pair = [song for song in songs[name] if song.era == session.era]
            if not pair and complete:
                rivals, pair = list(found), songs[name]
            if len(rivals) == 1 and len(pair) == 1 and id(pair[0]) not in joined:
                joined[id(pair[0])] = session
                gone.add(id(session))
    return tuple(
        replace(result, recording=joined[id(result)]) if id(result) in joined else result
        for result in results
        if id(result) not in gone
    )
