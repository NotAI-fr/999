"""The colours of the terminal app: soft layers instead of boxes and lines."""

from __future__ import annotations

from textual.theme import Theme

# ground: behind everything. block, raised: tinted layers on top of it.
# picked: the chosen row or tab. faint: secondary text.
DARK = {
    "ground": "#17151d", "block": "#211e29", "raised": "#2e2a39", "picked": "#463c66",
    "ink": "#e8e3f0", "faint": "#b7afc6", "tint": "#c3b0f7", "good": "#9fd8b0", "bad": "#f2a3ad",
}
LIGHT = {
    "ground": "#f6f3fa", "block": "#ebe6f2", "raised": "#dfd8ea", "picked": "#d3c4f7",
    "ink": "#231e2e", "faint": "#595167", "tint": "#583dab", "good": "#1d5f34", "bad": "#9b2538",
}


def theme(name: str, colors: dict[str, str], *, dark: bool) -> Theme:
    """Give Textual's own parts, such as notifications, the same colours."""

    return Theme(
        name=name,
        dark=dark,
        primary=colors["tint"],
        accent=colors["tint"],
        foreground=colors["ink"],
        background=colors["ground"],
        surface=colors["block"],
        panel=colors["raised"],
        success=colors["good"],
        error=colors["bad"],
        variables=dict(colors),
    )


THEMES = (theme("999-dark", DARK, dark=True), theme("999-light", LIGHT, dark=False))
