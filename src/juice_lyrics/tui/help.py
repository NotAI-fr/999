"""Human-readable keyboard guide for the implemented TUI actions."""

from textual.app import ComposeResult
from textual.containers import Container, VerticalScroll
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Static


# Keep descriptions here alongside the screen action inventory. The same concise
# labels are reused by screen footers; this is not a second executable keymap.
KEY_GUIDE: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("Global", (("1–5", "Switch sections (outside text entry)"),
                ("r", "Refresh current section"), ("?", "Open Help"),
                ("q", "Quit"), ("Esc", "Close dialog or return from details"))),
    ("Preview player", (("P", "Pause or resume; after the end, play again"),
                        ("[ / ]", "Back / forward 5 seconds"),
                        ("< / >", "Previous / next song on the page of results it came from"),
                        ("+", "Add the playing song to Downloads"),
                        ("X", "Stop and close the player"),
                        ("Mouse", "Click the time line to jump, or a button"))),
    ("Browse", (("↑/↓ or j/k", "Move through results"), ("Enter", "Show song details"),
                ("l", "Listen to the song before acquiring it; again to pause (needs mpv).\n" + " " * 24 + "Without main audio, its session edit plays"),
                ("/", "Focus search; Enter searches (titles match alternate titles too)"),
                ("Search in", "Switch between title search and lyric search"),
                ("Space", "Mark or unmark song"),
                ("M", "Toggle marks on this page"), ("u", "Clear marks"),
                ("a", "Add current or marked songs to Downloads"),
                ("s", "Add the session edit (all takes combined) to Downloads"),
                ("S", "Add the studio session files (ProTools/Logic zip) to Downloads"),
                ("c", "Show cover art (fetched only when asked)"),
                ("n / p", "Next / previous catalogue page"),
                ("PgUp/PgDn", "Scroll loaded results"), ("Home/End", "First / last result"))),
    ("Library", (("↑/↓ or j/k", "Select a song"), ("Enter", "Open song details"),
                 ("/", "Search songs by title or filename"),
                 ("f", "Search local lyrics offline"),
                 ("r", "Refresh Library safely"),
                 ("x", "More / Advanced tools"),
                 ("Esc", "Return from song details"),
                 ("PgUp/PgDn", "Scroll tracks or details"), ("Home/End", "First / last song"))),
    ("Song details", (("↑/↓ + Enter", "Choose a contextual song action"),
                       ("a", "Add or refresh lyrics using preview"),
                       ("c", "Choose or change catalogue match"),
                       ("x", "More song tools"))),
    ("More / Advanced (x)", (("n", "Check all songs for corrected lyrics"),
                              ("g", "Find confirmed missing catalogue recordings"),
                              ("v", "Run read-only verification"),
                              ("b", "Browse and restore backups"),
                              ("p", "Check optional rmpc integration"),
                              ("l", "Preview and maintain lyrics"))),
    ("Search Lyrics", (("Type", "Search normalized local lyric text"),
                       ("↑/↓", "Move through matching tracks"),
                       ("Enter", "Open the selected Library track"),
                       ("Esc", "Return to Library"))),
    ("Lyric Updates (n)", (("↑/↓ or j/k", "Select song and view the lyric diff"),
                           ("Space / a", "Toggle one / all songs"),
                           ("y", "Apply selected (confirmation, backups first)"),
                           ("Esc", "Return to Library"))),
    ("Missing Library", (("↑/↓ or j/k", "Select missing recording"),
                         ("/", "Filter loaded catalogue recordings"),
                         ("a", "Add selected recording to Downloads"),
                         ("Esc", "Return to Library"))),
    ("Downloads", (("↑/↓ or j/k", "Select queue item"), ("Enter", "Item details"),
                   ("d", "Download selected song"), ("t", "Retry failed song"),
                   ("A", "Download entire queue (confirmation)"),
                   ("s", "Stop after the current song"),
                   ("x", "Remove selected waiting/failed item"),
                   ("c", "Clear waiting/failed queue (confirmation)"),
                   ("H", "Clear completed history"),
                   ("PgUp/PgDn", "Scroll queue or details"), ("Home/End", "First / last item"))),
    ("Settings", (("↑/↓ or j/k", "Inspect setting"), ("r", "Refresh"),
                  ("PgUp/PgDn", "Scroll settings"), ("Home/End", "First / last setting"))),
    ("Backups", (("↑/↓ or j/k", "Select backup"), ("r", "Review restore confirmation"),
                 ("Esc", "Return to Library"))),
    ("Confirmations", (("y", "Confirm immediately"), ("n / Esc", "Cancel immediately"),
                      ("Enter", "Choose focused action (Cancel initially)"),
                      ("Tab / Shift+Tab / ←/→", "Move between actions"))),
)


def guide_text() -> str:
    return "\n\n".join(
        f"{heading}\n{'─' * len(heading)}\n" + "\n".join(f"{key:<24}{description}" for key, description in rows)
        for heading, rows in KEY_GUIDE
    )


class HelpScreen(ModalScreen[None]):
    """Scrollable, globally available keyboard guide."""

    def compose(self) -> ComposeResult:
        with Container(id="help-dialog"):
            yield Static("Keyboard help", id="help-title")
            with VerticalScroll(id="help-scroll"):
                yield Static(guide_text(), id="help-content", markup=False)
            yield Static("↑↓ / PgUp/PgDn Scroll   Esc Close", id="help-footer", markup=False)

    def on_mount(self) -> None:
        self.query_one("#help-scroll", VerticalScroll).focus()

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "question_mark", "q"}:
            self.dismiss(None)
        elif event.key in {"1", "2", "3", "4", "5"}:
            pass
        else:
            return
        event.prevent_default()
        event.stop()
