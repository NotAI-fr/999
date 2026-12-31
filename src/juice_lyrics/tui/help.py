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
    ("Library", (("↑ ↓", "Choose a song. PgUp, PgDn, Home and End work too"),
                 ("/", "Search titles, albums and the lyrics on your disk"),
                 ("Tab", "Next list: new lyrics, songs without lyrics, songs with a problem"),
                 ("y", "Read the lyrics"),
                 ("Enter", "Lyrics, song info, get the lyrics from the site, choose which song it is"),
                 ("r", "Look for new songs in your music folder"),
                 ("Esc", "Clear the search"),
                 ("m", "Also finds missing lyrics and songs, checks files, goes back to a backup"))),
    ("New lyrics, in Library", (("u", "Update all songs except your own versions, or the ticked ones. Asks first and makes a backup"),
                                ("Space", "Tick a song"),
                                ("Enter", "Update only this song, and the rest of the song menu"),
                                ("r", "Compare with the site again"))),
    ("Songs you don't have", (("↑ ↓", "Choose a song"), ("/", "Search these songs"),
                              ("a", "Download the song"), ("Esc", "Back to Library"))),
    ("Downloads", (("↑ ↓", "Choose a song. PgUp, PgDn, Home and End work too"),
                   ("d", "Download everything that waits, again to pause after the current song"),
                   ("a", "Download the chosen song, or try it again when it failed"),
                   ("x", "Remove a waiting or failed song"),
                   ("Enter", "Song info and the keys above"),
                   ("m", "Also clears waiting, failed or finished songs"))),
    ("Home", (("/", "Search all songs. The results open in Browse"),
              ("Tab", "Next card. The arrow keys work too when no song is playing"),
              ("Enter", "Open the chosen card"),
              ("r", "Look for corrected lyrics now"))),
    ("Settings", (("↑ ↓", "Choose a setting"), ("Enter", "Change it. It is saved at once"),
                  ("m", "Also shows the advanced settings and file paths"), ("Esc", "Back"))),
    ("Questions", (("y", "Confirm immediately"), ("n / Esc", "Cancel immediately"),
                      ("Enter", "Choose focused action (Cancel initially)"),
                      ("Tab / Shift+Tab / ←/→", "Move between actions"))),
)


_PLACES = {
    "home": ("Home",),
    "browse": ("Browse",),
    "library": ("Library", "New lyrics, in Library", "Songs you don't have"),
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
