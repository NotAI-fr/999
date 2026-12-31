"""Home: search first, then what needs you."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from rich.text import Text
from textual.binding import Binding
from textual.containers import Container
from textual.events import Click, Key, Resize, ScreenResume
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Input, Static
from textual.worker import Worker, WorkerState

from ...services import LibraryStatus
from ...services.download_queue import DownloadQueueItemStatus, DownloadQueueSnapshot
from ...services.lyrics_news import check_is_due, read_news, run_check
from ...services.lyrics_updates import LyricsUpdateReport
from ..dates import day
from ..player_bar import fit
from .base import HubScreen, Keys

_MOST_RECENT = 8
_FAILED = {
    DownloadQueueItemStatus.FAILED,
    DownloadQueueItemStatus.NEEDS_ATTENTION,
}


@dataclass(frozen=True, slots=True)
class CardText:
    """What a card says: one clear line, a quieter one, and how far a download is."""

    line: str
    more: str = ""
    progress: float | None = None
    bad: bool = False
    # Whether there is something to do here.
    wants_you: bool = False


class HomeCard(Static):
    can_focus = False

    class Chosen(Message):
        def __init__(self, card: HomeCard) -> None:
            self.card = card
            super().__init__()

    def __init__(self, title: str, *, id: str) -> None:
        super().__init__("", id=id, markup=False)
        self.heading = title
        self.says = CardText("Loading…")

    def say(self, says: CardText) -> None:
        if says != self.says:
            self.says = says
            self.draw()

    def draw(self) -> None:
        picked = self.has_class("-picked")
        colors = self.app.theme_variables
        faint = f"not bold {colors['ink' if picked else 'faint']}"
        text = Text(self.heading, "bold")
        text.append("\n" if self.screen.has_class("-home-stacked") else "\n\n")
        text.append(self.says.line, f"not bold {colors['bad' if self.says.bad and not picked else 'ink']}")
        if self.says.progress is not None:
            width = max(1, self.content_size.width)
            done = min(width, int(width * self.says.progress))
            text.append("\n" + "━" * done, f"not bold {colors['tint']}")
            text.append("━" * (width - done), f"not bold {colors['block' if picked else 'raised']}")
        if self.says.more:
            text.append("\n" + self.says.more, faint)
        self.update(text)

    def on_mount(self) -> None:
        self.draw()

    def on_resize(self, event: Resize) -> None:
        self.draw()

    def on_click(self, event: Click) -> None:
        self.post_message(self.Chosen(self))


class HomeInput(Input):
    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "down", "tab"}:
            self.screen.set_focus(None)
        elif event.key == "question_mark":
            self.app.action_show_help()
        elif event.key != "slash":
            return
        event.prevent_default()
        event.stop()


class HomeScreen(HubScreen):
    """Search, downloads, corrected lyrics, the library, and the newest songs."""

    BINDINGS = [
        Binding("/", "focus_search", "Search", show=False),
        Binding("tab", "next_card(1)", "Next", show=False),
        Binding("shift+tab", "next_card(-1)", "Previous", show=False),
    ]

    def __init__(
        self,
        settings: Any,
        *,
        library_status_provider: Callable[[Any], LibraryStatus],
        library_snapshot_provider: Callable[[Any], Any],
        queue_provider: Callable[[], DownloadQueueSnapshot],
        lyrics_check_provider: Callable[..., LyricsUpdateReport],
    ) -> None:
        super().__init__("home", "Home")
        self.settings = settings
        self._library_status_provider = library_status_provider
        self._library_snapshot_provider = library_snapshot_provider
        self._queue_provider = queue_provider
        self._lyrics_check_provider = lyrics_check_provider
        self.status: LibraryStatus | None = None
        self.queue: DownloadQueueSnapshot | None = None
        self.selected = 0
        self._moved = False  # Until the user chooses, the card that wants them is picked.
        self._library_worker: Worker | None = None
        self._queue_worker: Worker | None = None
        self._check_worker: Worker | None = None

    def compose_content(self) -> Iterable[Widget]:
        with Container(id="home-search"):
            yield HomeInput(placeholder="Search songs", id="home-query")
        with Container(id="home-cards"):
            yield HomeCard("Downloads", id="home-downloads")
            yield HomeCard("New lyrics", id="home-lyrics")
            yield HomeCard("Your library", id="home-library")
        yield Static("", id="home-recent", markup=False)

    def keys(self) -> Keys:
        return (("/", "Search"), ("Tab", "Choose"), ("Enter", "Open"), ("m", "Settings and more"))

    # -- loading ---------------------------------------------------------------

    def on_mount(self) -> None:
        super().on_mount()
        self._show_choice()
        self._show_news()
        self._load_library()
        self._load_queue()
        if check_is_due(self.settings, read_news(self.settings)):
            self._check_lyrics()

    def on_screen_resume(self, event: ScreenResume) -> None:
        # The numbers may have changed in another section.
        if self.status is None and self._library_worker is None:
            self._load_library()
        if self._queue_worker is None:
            self._load_queue()
        self._show_news()
        self.show_download()

    def refresh_snapshot(self) -> None:
        self._load_library()
        self._load_queue()
        self._check_lyrics()

    def invalidate_snapshot(self) -> None:
        """The music folder changed."""

        self.status = None
        self._library_worker = None
        if self.is_mounted and self.app.screen is self:
            self._load_library()
            self._load_queue()

    def invalidate_queue(self) -> None:
        """The downloads ended."""

        self._queue_worker = None
        if self.is_mounted and self.app.screen is self:
            self._load_queue()

    def _load_library(self) -> None:
        self._library_worker = self._run("library", lambda: self._library_status_provider(self.settings))

    def _load_queue(self) -> None:
        self._queue_worker = self._run("queue", self._queue_provider)

    def _check_lyrics(self) -> None:
        """Compare the lyrics with the site. Only looks, never changes a file."""

        if self._check_worker is not None:
            return
        self._check_worker = self._run("lyrics", lambda: run_check(
            self._lyrics_check_provider,
            self.settings,
            self._library_snapshot_provider(self.settings),
            lambda stage, index, total: None,
            lambda: not self.app.is_running,
        ))
        self._show_news()

    def _run(self, name: str, job: Callable[[], Any]) -> Worker:
        return self.run_worker(job, thread=True, exclusive=True, group=f"home-{name}", exit_on_error=False)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state not in {WorkerState.SUCCESS, WorkerState.ERROR} or not self.app.is_running:
            return
        failed = event.state is WorkerState.ERROR
        result = None if failed else event.worker.result
        if event.worker is self._library_worker:
            self._library_worker = None
            self.status = result
            self._show_library(str(event.worker.error) if failed else "")
        elif event.worker is self._queue_worker:
            self._queue_worker = None
            self.queue = result
            self.show_download()
            self._show_recent()
        elif event.worker is self._check_worker:
            self._check_worker = None
            if result is not None:
                self.app.lyrics_checked(result)
            self._show_news(failed=failed)
        else:
            return
        self._pick_what_matters()

    # -- cards -----------------------------------------------------------------

    @property
    def cards(self) -> list[HomeCard]:
        return list(self.query(HomeCard))

    def show_download(self) -> None:
        """Draw the Downloads card. Called for every step of a running download."""

        if not self.is_mounted:
            return
        activity = self.app.download_runner.activity
        card = self.query_one("#home-downloads", HomeCard)
        if activity.running:
            song = activity.song
            left = max(0, activity.total - max(1, activity.position))
            more = f"{left} more to go" if left else ""
            if song is None:
                card.say(CardText("Starting…", more))
                return
            part = song.bytes_written / song.total_bytes if song.total_bytes else 0
            room = max(8, card.content_size.width - 6)
            card.say(CardText(f"{fit(activity.title or 'One song', room)} {min(100, int(part * 100)):>4}%", more, min(1, part)))
        elif self.queue is None:
            card.say(CardText("Loading…") if self._queue_worker else CardText("The list could not be read", bad=True))
        elif failed := sum(item.status in _FAILED for item in self.queue.items):
            waiting = self.queue.queued_count
            card.say(CardText(
                f"{_songs(failed)} did not download", f"{waiting} waiting" if waiting else "", bad=True, wants_you=True,
            ))
        elif self.queue.queued_count:
            card.say(CardText(f"{_songs(self.queue.queued_count)} waiting", "Start them there", wants_you=True))
        else:
            card.say(CardText("Nothing to download"))

    def _show_library(self, problem: str = "") -> None:
        card = self.query_one("#home-library", HomeCard)
        status = self.status
        if status is None:
            card.say(CardText("Your songs could not be read", problem, bad=True))
        elif not status.track_count:
            card.say(CardText("No songs yet", "Search for one to start"))
        else:
            missing = status.missing_or_invalid_count
            card.say(CardText(
                _songs(status.track_count), f"{missing:,} without lyrics" if missing else "All with lyrics",
            ))

    def _show_news(self, *, failed: bool = False) -> None:
        card = self.query_one("#home-lyrics", HomeCard)
        news = read_news(self.settings)
        if self._check_worker is not None:
            card.say(CardText("Looking for corrected lyrics…"))
        elif failed:
            card.say(CardText("The site could not be reached", bad=True))
        elif news is None:
            card.say(CardText("Not compared with the site yet"))
        elif news.songs:
            verb = "was" if news.songs == 1 else "were"
            card.say(CardText(f"{_songs(news.songs)} {verb} corrected on the site", wants_you=True))
        else:
            card.say(CardText("Same as on the site", f"Checked {day(news.checked_at)}"))

    def _show_recent(self) -> None:
        recent = self.query_one("#home-recent", Static)
        songs = self.queue.completed[:_MOST_RECENT] if self.queue is not None else ()
        if not songs:
            recent.update("")
            return
        faint = self.app.theme_variables["faint"]
        title = max(12, min(44, (self.size.width - 12) // 2))
        text = Text("Added lately\n", faint, no_wrap=True)
        for song in songs:
            text.append(f"\n{fit(song.title, title - 2)}  ", self.app.theme_variables["ink"])
            text.append(f"{fit(song.era or '', 10)}  {day(song.finished_at)}")
        recent.update(text)

    # -- choosing --------------------------------------------------------------

    def _pick_what_matters(self) -> None:
        if self._moved:
            return
        wanted = next((index for index, card in enumerate(self.cards) if card.says.wants_you), 0)
        if wanted != self.selected:
            self.selected = wanted
            self._show_choice()

    def _show_choice(self) -> None:
        for index, card in enumerate(self.cards):
            card.set_class(index == self.selected, "-picked")
            card.draw()

    def action_next_card(self, step: int) -> None:
        self.set_focus(None)
        self._moved = True
        self.selected = (self.selected + step) % len(self.cards)
        self._show_choice()

    def on_home_card_chosen(self, event: HomeCard.Chosen) -> None:
        self._moved = True
        self.selected = self.cards.index(event.card)
        self._show_choice()
        self._open()

    def _open(self) -> None:
        card = self.cards[self.selected].id
        if card == "home-downloads":
            self.app.action_show_section("downloads")
        elif card == "home-lyrics":
            self.app.open_library("new")
        elif self.status is not None and self.status.missing_or_invalid_count:
            self.app.open_library("no-lyrics")
        else:
            self.app.open_library("all")

    def on_key(self, event: Key) -> None:
        if isinstance(self.app.focused, Input):
            return
        if event.key == "enter":
            self._open()
        elif event.key in {"down", "right"} and self._arrows_are_free(event.key):
            self.action_next_card(1)
        elif event.key in {"up", "left"} and self._arrows_are_free(event.key):
            self.action_next_card(-1)
        else:
            return
        event.prevent_default()
        event.stop()

    def _arrows_are_free(self, key: str) -> bool:
        """Left and right skip in the song while one plays, like everywhere."""

        return key in {"up", "down"} or self.app.preview.snapshot.track is None

    def action_focus_search(self) -> None:
        self.set_focus(self.query_one("#home-query", Input))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        query = event.value.strip()
        self.set_focus(None)
        if query:
            event.input.value = ""
            self.app.search_songs(query)

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self.set_class(event.size.width < 90, "-home-stacked")
        for card in self.cards:
            card.draw()
        self._show_recent()


def _songs(count: int) -> str:
    return "1 song" if count == 1 else f"{count:,} songs"
