"""A list that only draws the rows on screen, however long it is."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from rich.segment import Segment
from rich.style import Style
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
    COMPONENT_CLASSES = {"row-list--selected"}

    def __init__(self, message: str = "", *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._lines: Sequence[str] = message.splitlines()
        self._row: Callable[[int], str | Text] = self._lines.__getitem__
        self._count = len(self._lines)
        self._selected: int | None = None

    @property
    def selected(self) -> int | None:
        """The highlighted row, or None. The highlight covers the padding too."""

        return self._selected

    @selected.setter
    def selected(self, row: int | None) -> None:
        previous, self._selected = self._selected, row
        self.redraw(*(changed for changed in {previous, row} if changed is not None))

    def show(self, count: int, row: Callable[[int], str | Text]) -> None:
        resized = count != self._count
        self._count, self._row = count, row
        self.refresh(layout=resized)

    def show_lines(self, lines: Sequence[str | Text]) -> None:
        self.show(len(lines), lines.__getitem__)

    def show_message(self, message: str) -> None:
        self._selected = None
        self.show_lines(message.splitlines())

    def redraw(self, *rows: int) -> None:
        regions = [Region(0, row, self.outer_size.width, 1) for row in rows if 0 <= row < self._count]
        if regions:
            self.refresh(*regions)

    @property
    def content(self) -> str:
        """Every row as text."""

        return "\n".join(str(self._row(index)) for index in range(self._count))

    def render(self) -> str:
        return self.content

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return container.width

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return self._count

    def render_lines(self, crop: Region) -> list[Strip]:
        strips = super().render_lines(crop)
        if self._selected is not None and crop.y <= self._selected < crop.bottom:
            # Colour the whole width, with the padding at both ends.
            background = Style(bgcolor=self.get_component_rich_style("row-list--selected").bgcolor)
            index = self._selected - crop.y
            strips[index] = Strip(
                [Segment(text, (style or Style()) + background, control) for text, style, control in strips[index]]
            )
        return strips

    def render_line(self, y: int) -> Strip:
        width, style = self.size.width, self.rich_style
        if not 0 <= y < self._count:
            return Strip.blank(width, style)
        if y == self._selected:
            style += self.get_component_rich_style("row-list--selected")
        row = self._row(y)
        text = row.copy() if isinstance(row, Text) else Text(row)
        text.no_wrap, text.end = True, ""
        text.truncate(width, overflow="ellipsis")
        return Strip(Segment.apply_style(text.render(self.app.console), style)).adjust_cell_length(width, style)
