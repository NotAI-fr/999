"""The colours of the terminal app: soft layers instead of boxes and lines."""

from __future__ import annotations

from collections.abc import Mapping

from textual.color import Color
from textual.theme import Theme

# ground: behind everything. block, raised: tinted layers on top of it.
# picked: the chosen row or tab. faint: secondary text. on_tint: text on tint.
# These fixed colours are for terminals that do not tell their own.
DARK = {
    "ground": "#17151d", "block": "#211e29", "raised": "#2e2a39", "picked": "#463c66",
    "on_tint": "#17151d", "ink": "#e8e3f0", "faint": "#b7afc6", "tint": "#c3b0f7", "good": "#9fd8b0", "bad": "#f2a3ad",
}
LIGHT = {
    "ground": "#f6f3fa", "block": "#ebe6f2", "raised": "#dfd8ea", "picked": "#d3c4f7",
    "on_tint": "#f6f3fa", "ink": "#231e2e", "faint": "#595167", "tint": "#583dab", "good": "#1d5f34", "bad": "#9b2538",
}


def contrast(first: Color, second: Color) -> float:
    """How well one colour reads on the other, from 1 to 21. Text needs 4.5."""

    def light(color: Color) -> float:
        red, green, blue = (
            part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in color.normalized
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    low, high = sorted((light(first), light(second)))
    return (high + 0.05) / (low + 0.05)


def from_terminal(found: Mapping[str, str]) -> dict[str, str] | None:
    """The layers and text colours in the terminal's own colours.

    The ground is the terminal's background itself, so a see-through terminal
    stays see-through. None when the terminal did not say enough.
    """

    if not {"foreground", "background"} <= found.keys():
        return None
    ground, ink = Color.parse(found["background"]), Color.parse(found["foreground"])
    end = Color.parse("#ffffff" if ground.brightness < 0.5 else "#000000")
    spare = DARK if ground.brightness < 0.5 else LIGHT
    tint, good, bad = (
        Color.parse(found.get(name, spare[ours])) for name, ours in (("blue", "tint"), ("green", "good"), ("red", "bad"))
    )
    layer = ink.blend(tint, 0.35)
    # A lighter mark on the chosen row where that lets the accent stay as it is.
    marks = [ground.blend(tint, part / 100) for part in range(30, 19, -2)]
    picked = next((mark for mark in marks if contrast(tint, mark) >= 4.5), marks[0])
    layers = [ground, ground.blend(layer, 0.06), ground.blend(layer, 0.13), picked]

    def readable(color: Color, towards: Color) -> Color:
        """The colour, moved only as far as it takes to read it on every layer."""

        for step in range(21):
            moved = color.blend(towards, step / 20)
            if all(contrast(moved, under) >= 4.5 for under in layers):
                return moved
        return towards

    ink = readable(ink, end)
    colors = {
        "block": layers[1], "raised": layers[2], "picked": layers[3], "on_tint": ground,
        "ink": ink, "faint": readable(ink.blend(ground, 0.35), ink),
        "tint": readable(tint, end), "good": readable(good, end), "bad": readable(bad, end),
    }
    return {"ground": "ansi_default", **{name: color.hex6 for name, color in colors.items()}}


def theme(name: str, colors: dict[str, str], *, dark: bool) -> Theme:
    """Give Textual's own parts, such as notifications, the same colours."""

    return Theme(
        name=name,
        dark=dark,
        primary=colors["tint"],
        accent=colors["tint"],
        foreground=colors["ink"],
        background=colors["on_tint"],
        surface=colors["block"],
        panel=colors["raised"],
        success=colors["good"],
        error=colors["bad"],
        variables=dict(colors),
    )


THEMES = (theme("999-dark", DARK, dark=True), theme("999-light", LIGHT, dark=False))
