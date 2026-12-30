"""Human-readable keyboard guide for the implemented TUI actions."""

from textual.app import ComposeResult
from textual.containers import Container, VerticalScroll
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Static


# One group per place; the sections decide what Help shows first. The names of
# the keys are typed here, so change them together with the screens.
KEY_GUIDE: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("Everywhere", (("1 2 3 4", "Home, Browse, Library, Downloads"),
                    ("/", "Search"), ("Enter", "What you can do with the selected song"),
                    ("m", "More: settings, refresh, player, quit"),
                    ("p", "Pause or resume the song you are listening to"),
                    ("← →", "Skip 5 seconds back or ahead"),
                    ("r", "Refresh"), ("Esc", "Close a window, leave a field, close the player"),
                    ("?", "Help"), ("q", "Quit"))),
    ("Browse", (("↑ ↓", "Choose a song. PgUp, PgDn, Home and End work too"),
                ("l", "Listen before you download, again to pause (needs mpv)"),
                ("a", "Download the song, or the ticked songs, straight away"),
                ("y", "Read the lyrics"),
                ("Space", "Tick a song, to download several at once"),
                ("Enter", "Listen, download, queue for later, lyrics, song info, session edit, session files, cover art"))),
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
    ("Questions", (("y", "Confirm immediately"), ("n / Esc", "Cancel immediately"),
                      ("Enter", "Choose focused action (Cancel initially)"),
                      ("Tab / Shift+Tab / ←/→", "Move between actions"))),
)


_PLACES = {
    "browse": ("Browse",),
    "library": ("Library", "Song details", "More / Advanced (x)", "Search Lyrics", "Lyric Updates (n)",
                "Missing Library", "Backups"),
    "downloads": ("Downloads",),
    "settings": ("Settings",),
}


def guide_text(section: str = "") -> str:
    """The keys of one section and the ones that work everywhere."""

    groups = dict(KEY_GUIDE)
    names = (*_PLACES.get(section, ()), "Everywhere", "Questions")
    return "\n\n".join(
        f"{name}\n" + "\n".join(f"  {key:<16}{description}" for key, description in groups[name]) for name in names
    )


class HelpScreen(ModalScreen[None]):
    """The keys of the section the user is in."""

    def __init__(self, section: str = "") -> None:
        super().__init__()
        self._section = section

    def compose(self) -> ComposeResult:
        with Container(id="help-dialog"):
            yield Static("Help", id="help-title")
            with VerticalScroll(id="help-scroll"):
                yield Static(guide_text(self._section), id="help-content", markup=False)
            yield Static("↑↓ Scroll   Esc Close", id="help-footer", markup=False)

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
