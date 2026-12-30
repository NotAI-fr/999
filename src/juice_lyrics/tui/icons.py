"""Small signs beside a song. Most need a Nerd Font in the terminal."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Icons:
    have: str
    waiting: str
    no_audio: str
    session: str
    ticked: str
    unticked: str


NERD = Icons(have="\uf00c", waiting="\uf017", no_audio="\uf05e", session="\uf130", ticked="\uf046", unticked="\uf096")
PLAIN = Icons(have="✓", waiting="◷", no_audio="⊘", session="◉", ticked="☑", unticked="☐")


def icon_set(name: str) -> Icons:
    return PLAIN if name == "plain" else NERD
