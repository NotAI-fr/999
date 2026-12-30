import asyncio

from textual.app import App
from textual.containers import VerticalScroll

from juice_lyrics.tui.row_list import RowList


def _screen_lines(app):
    return [strip.text.rstrip() for strip in app.screen._compositor.render_strips()]


def test_only_visible_rows_are_drawn_and_a_changed_row_is_redrawn():
    drawn, marked = [], [0]

    def row(index):
        drawn.append(index)
        return f"{'>' if index == marked[0] else ' '} {index} 歌" + "x" * 60

    class Demo(App):
        CSS = "VerticalScroll { scrollbar-size: 0 0; }"

        def compose(self):
            with VerticalScroll():
                yield RowList("Loading…")

    async def scenario():
        app = Demo()
        async with app.run_test(size=(20, 5)) as pilot:
            rows = app.query_one(RowList)
            assert _screen_lines(app)[0] == "Loading…"
            rows.show(5000, row)
            await pilot.pause()
            assert app.query_one(VerticalScroll).virtual_size.height == 5000
            assert max(drawn) < 10
            assert _screen_lines(app)[0].startswith("> 0") and _screen_lines(app)[0].endswith("…")

            drawn.clear()
            marked[0] = 1
            rows.redraw(0, 1)
            await pilot.pause()
            assert set(drawn) == {0, 1}
            assert [line[:3] for line in _screen_lines(app)[:3]] == ["  0", "> 1", "  2"]

            app.query_one(VerticalScroll).scroll_to(y=4000, animate=False)
            await pilot.pause()
            assert _screen_lines(app)[0].startswith("  4000")

    asyncio.run(scenario())
