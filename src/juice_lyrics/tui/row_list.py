"""A list that only draws the rows on screen, however long it is."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from rich.segment import Segment
from rich.text import Text
from textual.geometry import Region, Size
from textual.strip import Strip
from textual.widget import Widget


class RowList(Widget):
    """Rows of one line each, placed inside a scroll container.

    ``row`` is only asked for the lines that are visible. After changing how a
    row looks, call ``redraw`` with its number instead of showing the list again.
    """

    DEFAULT_CSS = "RowList { height: auto; }"

    def __init__(self, message: str = "", *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._lines: Sequence[str] = message.splitlines()
        self._row: Callable[[int], str] = self._lines.__getitem__
        self._count = len(self._lines)

    def show(self, count: int, row: Callable[[int], str]) -> None:
        resized = count != self._count
        self._count, self._row = count, row
        self.refresh(layout=resized)

    def show_lines(self, lines: Sequence[str]) -> None:
        self.show(len(lines), lines.__getitem__)

    def show_message(self, message: str) -> None:
        self.show_lines(message.splitlines())

    def redraw(self, *rows: int) -> None:
        regions = [Region(0, row, self.size.width, 1) for row in rows if 0 <= row < self._count]
        if regions:
            self.refresh(*regions)

    @property
    def content(self) -> str:
        """Every row as text."""

        return "\n".join(self._row(index) for index in range(self._count))

    def render(self) -> str:
        return self.content

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return container.width

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return self._count

    def render_line(self, y: int) -> Strip:
        width, style = self.size.width, self.rich_style
        if not 0 <= y < self._count:
            return Strip.blank(width, style)
        text = Text(self._row(y), no_wrap=True, end="")
        text.truncate(width, overflow="ellipsis")
        return Strip([Segment(text.plain, style)]).adjust_cell_length(width, style)
