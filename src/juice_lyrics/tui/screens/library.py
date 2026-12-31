"""The songs on disk, their lyrics, and what the site has corrected."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from enum import Enum
from pathlib import Path
from typing import Any

from rich.console import Group
from rich.text import Text
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.events import Click, Key, Resize, ScreenResume
from textual.geometry import Region
from textual.message import Message
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Input, Static
from textual.worker import Worker, WorkerState

from ...backup.manager import BackupRecord, delete_backup
from ...lyrics.engine import LocalLyricLine, read_local_lyrics
from ...services.catalogue import SongDetails, get_song_details_by_id
from ...services.download_queue import add_batch_to_download_queue, plan_queue_batch_additions
from ...services.hash_cache import forget_hashes
from ...services.library_index_sync import LibraryIndexSyncResult
from ...services.library_status import (
    LibraryLrcStatus,
    LibraryLyricStatus,
    LibraryMatchStatus,
    LibrarySnapshot,
    LibraryStateStatus,
    LibraryTrack,
)
from ...services.library_sync import LibrarySyncPlan, LibrarySyncResult, SyncEvent, SyncEventKind
from ...services.lyrics_news import run_check, save_news
from ...services.lyrics_search import (
    LyricsSearchIndex,
    LyricsSearchResult,
    build_lyrics_search_index,
    normalize_lyric_text,
)
from ...services.lyrics_updates import (
    LyricsApplyResult,
    LyricsUpdate,
    LyricsUpdateReport,
    apply_lyrics_updates,
    check_lyrics_updates,
)
from ...services.session_media import format_size
from ...services.song_memory import needs_recognising
from ...services.manual_identity import ManualIdentityResult, set_manual_identity
from ...services.missing_library import get_missing_library
from ...services.settings_snapshot import SettingsSnapshot
from ..dialogs import ConfirmDialog, LyricsDialog, MenuDialog, SongInfoDialog
from ..icons import icon_set
from ..player_bar import fit
from ..row_list import RowList
from ..song_info import basic_fields, fields_table, long_fields, main_fields
from . import new_lyrics
from .base import HubScreen, Keys
from .library_dialogs import (
    BackupBrowser,
    DeleteBackupsDialog,
    MaintenanceDialog,
    ManualMatchChoice,
    ManualMatchDialog,
    ManualSearchProvider,
    MissingLibraryDialog,
    MissingLibraryProvider,
    QueueAddProvider,
    QueuePlanProvider,
    RestoreDialog,
    RmpcDialog,
    lrc_note,
    track_length,
)

SnapshotProvider = Callable[[Any], LibrarySnapshot]
IndexSyncProvider = Callable[..., LibraryIndexSyncResult]
LyricsSearchProvider = Callable[..., LyricsSearchIndex]
ManualIdentityProvider = Callable[..., ManualIdentityResult]
CatalogueDetailsProvider = Callable[..., SongDetails | None]
PreviewProvider = Callable[..., LibrarySyncPlan]
ExecutionProvider = Callable[..., LibrarySyncResult]
BackupProvider = Callable[[], tuple[BackupRecord, ...]]
RestoreProvider = Callable[[Path, Path], int]
RmpcStatusProvider = Callable[[Any], SettingsSnapshot]
RmpcSetupProvider = Callable[[Path, Path], Path]
UpdateCheckProvider = Callable[..., LyricsUpdateReport]
UpdateApplyProvider = Callable[..., LyricsApplyResult]
LyricsReader = Callable[[Path], tuple[LocalLyricLine, ...]]

# Wait until the selection rests before asking the site about a song.
_DETAILS_DELAY = 0.25
# Shorter words are in nearly every song.
_LYRICS_FROM = 3
_WRITING = {"maintain", "apply", "restore"}


class View(str, Enum):
    ALL = "All"
    NEW = "New lyrics"
    NO_LYRICS = "No lyrics"
    PLAIN = "Without timing"
    UNKNOWN = "Not recognised"
    PROBLEM = "Problems"


class ViewTab(Static):
    """One of the lists above the songs."""

    class Chosen(Message):
        def __init__(self, view: View) -> None:
            self.view = view
            super().__init__()

    def __init__(self, view: View) -> None:
        super().__init__(view.value, markup=False)
        self.view = view

    def on_click(self) -> None:
        self.post_message(self.Chosen(self.view))


class LibraryInput(Input):
    """The search field. The list follows every letter."""

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "down"}:
            self.screen.set_focus(None)
        elif event.key == "question_mark":
            self.app.action_show_help()
        elif event.key != "slash":
            return
        event.prevent_default()
        event.stop()


class LibraryScreen(HubScreen):
    """The songs you have."""

    BINDINGS = [
        Binding("/", "focus_search", "Search", show=False),
        Binding("tab", "next_view(1)", "Next list", show=False),
        Binding("shift+tab", "next_view(-1)", "Previous list", show=False),
    ]

    def __init__(
        self,
        settings: Any,
        *,
        snapshot_provider: SnapshotProvider,
        index_sync_provider: IndexSyncProvider,
        preview_provider: PreviewProvider,
        execution_provider: ExecutionProvider,
        backup_provider: BackupProvider,
        restore_provider: RestoreProvider,
        rmpc_status_provider: RmpcStatusProvider,
        rmpc_setup_provider: RmpcSetupProvider,
        manual_search_provider: ManualSearchProvider,
        catalogue_details_provider: CatalogueDetailsProvider = get_song_details_by_id,
        manual_identity_provider: ManualIdentityProvider = set_manual_identity,
        missing_library_provider: MissingLibraryProvider = get_missing_library,
        queue_plan_provider: QueuePlanProvider = plan_queue_batch_additions,
        queue_add_provider: QueueAddProvider = add_batch_to_download_queue,
        lyrics_search_provider: LyricsSearchProvider = build_lyrics_search_index,
        update_check_provider: UpdateCheckProvider = check_lyrics_updates,
        update_apply_provider: UpdateApplyProvider = apply_lyrics_updates,
        lyrics_reader: LyricsReader = read_local_lyrics,
    ) -> None:
        super().__init__("library", "Library")
        self.settings = settings
        self._snapshot_provider = snapshot_provider
        self._index_sync_provider = index_sync_provider
        self._preview_provider = preview_provider
        self._execution_provider = execution_provider
        self._backup_provider = backup_provider
        self._restore_provider = restore_provider
        self._rmpc_status_provider = rmpc_status_provider
        self._rmpc_setup_provider = rmpc_setup_provider
        self._manual_search_provider = manual_search_provider
        self._details_provider = catalogue_details_provider
        self._manual_identity_provider = manual_identity_provider
        self._missing_library_provider = missing_library_provider
        self._queue_plan_provider = queue_plan_provider
        self._queue_add_provider = queue_add_provider
        self._lyrics_search_provider = lyrics_search_provider
        self._update_check_provider = update_check_provider
        self._update_apply_provider = update_apply_provider
        self._lyrics_reader = lyrics_reader
        self._icons = icon_set(settings.icons)

        self.snapshot: LibrarySnapshot | None = None
        self._tracks: dict[str, LibraryTrack] = {}
        self._search_text: dict[str, str] = {}
        self.view = View.ALL
        # The rows on screen: songs, or updates in the New lyrics list.
        self.rows: tuple[LibraryTrack | LyricsUpdate, ...] = ()
        self.selected_index = 0
        self.report: LyricsUpdateReport | None = None
        self.updates: tuple[LyricsUpdate, ...] = ()
        self.ticked: set[str] = set()
        self._lyrics_index: LyricsSearchIndex | None = None
        self._lyric_hits: dict[str, LyricsSearchResult] = {}
        self._details: dict[str, SongDetails] = {}
        self._details_timer: Timer | None = None
        # Work in the background, by name, with what to do with the result.
        self.jobs: dict[str, tuple[Worker, Callable[[Any, str | None], None]]] = {}
        self._progress: dict[str, str] = {}
        self._note = ("", False)
        self._window: ModalNote | None = None
        # A window that should open when the user is back in this section.
        self._waiting_window: Callable[[], None] | None = None
        # The list to show once the songs are read.
        self._opening: View | None = None

    def compose_content(self) -> Iterable[Widget]:
        with Container(id="library-search"):
            yield LibraryInput(placeholder="Search your songs or lyrics", id="library-query")
        with Horizontal(id="library-views"):
            for view in View:
                yield ViewTab(view)
        yield Static("", id="library-status", markup=False)
        with Horizontal(id="library-main"):
            with VerticalScroll(id="library-tracks-scroll", can_focus=False):
                yield RowList("Loading your songs…", id="library-tracks")
            with VerticalScroll(id="library-details-scroll", can_focus=False):
                yield Static("", id="library-details", markup=False)

    def on_mount(self) -> None:
        super().on_mount()
        self._show_views()

    # -- background work -----------------------------------------------------

    def _run(self, name: str, job: Callable[[], Any], done: Callable[[Any, str | None], None], progress: str = "") -> None:
        """Do ``job`` on a thread, then call ``done`` with its result or its error."""

        worker = self.run_worker(job, thread=True, exclusive=True, group=f"library-{name}", exit_on_error=False)
        self.jobs[name] = (worker, done)
        if progress:
            self._progress[name] = progress
            self._note = ("", False)
        self._show_status()

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state not in {WorkerState.SUCCESS, WorkerState.ERROR}:
            return
        if not self.app.is_running:
            return  # 999 is closing.
        for name, (worker, done) in list(self.jobs.items()):
            if worker is event.worker:
                del self.jobs[name]
                self._progress.pop(name, None)
                if event.state is WorkerState.SUCCESS:
                    done(worker.result, None)
                else:
                    done(None, str(worker.error) or type(worker.error).__name__)
                self._show_status()

    def _tell_progress(self, name: str, message: str) -> None:
        # Runs on the thread of the job.
        def show() -> None:
            if name in self.jobs:
                self._progress[name] = message
                self._show_status()

        try:
            self.app.call_from_thread(show)
        except RuntimeError:
            pass  # 999 is closing.

    @property
    def writing(self) -> bool:
        """Whether files in the music folder are being changed."""

        return bool(_WRITING & self.jobs.keys())

    def _open_when_here(self, show: Callable[[], None]) -> None:
        """Open a window now, or when the user comes back to this section."""

        if self.app.screen is self:
            show()
        else:
            self._waiting_window = show

    # -- loading -------------------------------------------------------------

    def on_screen_resume(self, event: ScreenResume) -> None:
        if self.snapshot is None and "scan" not in self.jobs:
            self.refresh_snapshot()
        self.call_after_refresh(self._scroll_to_selection)
        if self._waiting_window is not None:
            show, self._waiting_window = self._waiting_window, None
            show()

    def refresh_snapshot(self, message: str = "", *, verify: bool = False) -> None:
        """Read the music folder again. ``message`` is shown when that is done."""

        if "sync" in self.jobs:
            return

        def scan() -> LibrarySnapshot:
            if verify:
                forget_hashes()  # Reads every file in full.
            return self._snapshot_provider(self.settings)

        def done(snapshot: LibrarySnapshot | None, error: str | None) -> None:
            if snapshot is None:
                self._say(f"Your library could not be read: {error}", bad=True)
                if self.snapshot is None:
                    self.query_one("#library-tracks", RowList).show_message("")
                return
            self._show_snapshot(snapshot)
            if not snapshot.directory_exists:
                self._say(snapshot.warnings[0] if snapshot.warnings else "The music folder is not there.", bad=True)
            elif verify:
                count = self._counts()[View.PROBLEM]
                self._say(f"Checked every file. {_songs(count) if count else 'None'} with a problem.")
                if count:
                    self.show_view(View.PROBLEM, keep_note=True)
            elif message:
                self._say(message)
            elif snapshot.warnings:
                self._say(" ".join(snapshot.warnings), bad=True)
            if snapshot.directory_exists and needs_recognising(self.settings, snapshot):
                self.sync_library(quiet=True)

        self._run("scan", scan, done, "Checking every file…" if verify else "Reading your songs…")

    def invalidate_snapshot(self) -> None:
        """The music folder changed, for example because a download finished."""

        self.snapshot = None
        self.jobs.pop("scan", None)
        self._progress.pop("scan", None)
        if self.is_mounted and self.app.screen is self:
            self.refresh_snapshot()

    def action_refresh_library(self) -> None:
        if self.view is View.NEW:
            self._check_updates()
        else:
            self.sync_library()

    def sync_library(self, *, quiet: bool = False) -> None:
        """Look for new files and find out which songs they are. Changes no music.

        ``quiet`` is for when 999 does this by itself: it only says what it found.
        """

        if "sync" in self.jobs:
            return
        self.jobs.pop("scan", None)
        self._progress.pop("scan", None)
        previous = self.snapshot

        def done(result: LibraryIndexSyncResult | None, error: str | None) -> None:
            if quiet:
                if result is not None:
                    self._show_snapshot(result.snapshot)
                    if result.identified:
                        self._say(f"Recognised {_songs(result.identified)}.")
                return
            if result is None:
                self._say(f"Your library could not be refreshed: {error}", bad=True)
                return
            self._show_snapshot(result.snapshot)
            message, bad = _sync_message(result)
            self._say(message, bad=bad)

        self._run(
            "sync",
            lambda: self._index_sync_provider(
                self.settings, previous_snapshot=previous, stopped=lambda: not self.app.is_running
            ),
            done, "Recognising your songs…" if quiet else "Looking for new songs…",
        )

    def _show_snapshot(self, snapshot: LibrarySnapshot) -> None:
        self.snapshot = snapshot
        self._tracks = {track.reference: track for track in snapshot.tracks}
        self._search_text = {
            track.reference: normalize_lyric_text(
                " ".join(filter(None, (track.title, track.matched_title, track.filename, track.album)))
            )
            for track in snapshot.tracks
        }
        self._lyrics_index = None
        opening, self._opening = self._opening, None
        if opening is not None:
            self.view = opening if opening is View.NEW or self._counts()[opening] else View.ALL
        self._show_views()
        self._filter()
        if self.view is View.NEW and self.report is None:
            self._check_updates()

    # -- lists and search ----------------------------------------------------

    def action_focus_search(self) -> None:
        self.set_focus(self.query_one("#library-query", Input))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.set_focus(None)

    def on_input_changed(self, event: Input.Changed) -> None:
        self._note = ("", False)
        self._filter()
        if self._query:
            self._select(0)  # The best match, also when another song was selected.

    @property
    def _query(self) -> str:
        return normalize_lyric_text(self.query_one("#library-query", Input).value)

    def _counts(self) -> dict[View, int]:
        tracks = self._tracks.values()
        return {
            View.ALL: len(self._tracks),
            View.NEW: len(self.updates),
            **{
                view: sum(_belongs(track, view) for track in tracks)
                for view in (View.NO_LYRICS, View.PLAIN, View.UNKNOWN, View.PROBLEM)
            },
        }

    def _show_views(self) -> None:
        counts = self._counts()
        for tab in self.query(ViewTab):
            count = counts[tab.view]
            # New lyrics has no number until the site was asked.
            known = tab.view is not View.NEW or self.report is not None
            tab.update(f"{tab.view.value} {count:,}" if known else tab.view.value)
            tab.set_class(tab.view is self.view, "-current")
            tab.display = bool(count) or tab.view in {View.ALL, View.NEW, self.view}
        self.call_after_refresh(self._scroll_to_view)

    def _scroll_to_view(self) -> None:
        # In a narrow window the names of the lists do not all fit.
        for tab in self.query(ViewTab):
            if tab.view is self.view:
                self.query_one("#library-views").scroll_to_widget(tab, animate=False, immediate=True)

    def on_view_tab_chosen(self, event: ViewTab.Chosen) -> None:
        self.show_view(event.view)

    def action_next_view(self, step: int) -> None:
        self.set_focus(None)
        shown = [tab.view for tab in self.query(ViewTab) if tab.display]
        self.show_view(shown[(shown.index(self.view) + step) % len(shown)])

    def show_view(self, view: View, *, keep_note: bool = False) -> None:
        self.view = view
        if not keep_note:
            self._note = ("", False)
        self._show_views()
        self._filter()
        if view is View.NEW and self.report is None:
            self._check_updates()

    def _filter(self) -> None:
        """Show what is in the chosen list and fits the search."""

        selected = self.selected_reference
        query = self._query
        songs: Sequence[LibraryTrack | LyricsUpdate]
        if self.view is View.NEW:
            songs = self.updates
        else:
            songs = [track for track in self._tracks.values() if _belongs(track, self.view)]
        self._lyric_hits = {}
        if query:
            by_name = [song for song in songs if query in self._search_text.get(song.reference, "")]
            # Names with a word that starts like this come before "rain" in "train".
            by_name.sort(key=lambda song: f" {query}" not in f" {self._search_text[song.reference]}")
            named = {song.reference for song in by_name}
            if len(query) >= _LYRICS_FROM:
                if self._lyrics_index is not None:
                    self._lyric_hits = {
                        hit.reference: hit for hit in self._lyrics_index.search(query) if hit.reference not in named
                    }
                else:
                    self._load_lyrics_index()
            songs = [*by_name, *(song for song in songs if song.reference in self._lyric_hits)]
        self.rows = tuple(songs)
        self.selected_index = next(
            (index for index, song in enumerate(self.rows) if song.reference == selected), 0
        )
        self._show_rows()

    def _load_lyrics_index(self) -> None:
        if "index" in self.jobs or self.snapshot is None:
            return
        snapshot = self.snapshot

        def done(index: LyricsSearchIndex | None, error: str | None) -> None:
            if index is None:
                self._say(f"The lyrics could not be searched: {error}", bad=True)
            elif self.snapshot is snapshot:
                self._lyrics_index = index
                self._filter()
            elif self._query:
                self._load_lyrics_index()

        self._run("index", lambda: self._lyrics_search_provider(self.settings, snapshot), done, "Reading your lyrics…")

    def _show_rows(self) -> None:
        rows = self.query_one("#library-tracks", RowList)
        if self.rows:
            rows.show(len(self.rows), self._row)
            rows.selected = self.selected_index
        else:
            rows.show_message(self._empty_message())
        self._show_details()
        self._show_status()
        self.show_keys()
        self.call_after_refresh(self._scroll_to_selection)

    def _empty_message(self) -> str:
        if self.snapshot is None and not self._tracks:
            return "Loading your songs…"
        if not self._tracks:
            return "No songs here yet. Press 2 to find some."
        if self._query:
            return "" if "index" in self.jobs else "No songs found."
        if self.view is View.NEW:
            return "Your lyrics are the same as on the site." if self.report is not None and "check" not in self.jobs else ""
        return "Nothing in this list."

    @property
    def selected(self) -> LibraryTrack | LyricsUpdate | None:
        return self.rows[self.selected_index] if self.rows else None

    @property
    def selected_reference(self) -> str | None:
        song = self.selected
        return song.reference if song is not None else None

    @property
    def selected_track(self) -> LibraryTrack | None:
        return self._tracks.get(self.selected_reference or "")

    def _row(self, index: int) -> Text:
        song = self.rows[index]
        width = self.query_one("#library-tracks", RowList).size.width
        colors = self.app.theme_variables
        faint = colors["ink"] if index == self.selected_index else colors["faint"]
        text = Text(no_wrap=True)
        if self.view is View.NEW and self.ticked:
            ticked = song.reference in self.ticked
            text.append(
                f"{self._icons.ticked if ticked else self._icons.unticked}  ", colors["tint"] if ticked else faint
            )
            width -= 3
        length = "" if isinstance(song, LyricsUpdate) else track_length(song)
        width -= 6 if length else 0
        hit = self._lyric_hits.get(song.reference)
        if hit is not None:
            note = f"“{hit.matching_line}”"
        else:
            note = new_lyrics.label(song) if isinstance(song, LyricsUpdate) else _exception(song)
        # Long titles only get cut when there is something to say beside them.
        title_width = max(10, width // 2) if note else width
        text.append(fit(song.title, title_width - 1) + " ")
        text.append(fit(note, max(0, width - title_width)), faint)
        return text.append(f"{length:>5} " if length else "", faint)

    def _select(self, index: int) -> None:
        if not self.rows:
            return
        index = max(0, min(len(self.rows) - 1, index))
        if index == self.selected_index:
            return
        self.selected_index = index
        self._note = ("", False)
        self.query_one("#library-tracks", RowList).selected = index
        self._scroll_to_selection()
        self._show_details()
        self._show_status()
        self.show_keys()

    def _scroll_to_selection(self) -> None:
        if self.rows:
            self.query_one("#library-tracks-scroll", VerticalScroll).scroll_to_region(
                Region(0, self.selected_index, 1, 1), animate=False, immediate=True, x_axis=False,
            )

    def on_click(self, event: Click) -> None:
        if event.widget is self.query_one("#library-tracks", RowList) and event.y < len(self.rows):
            again = event.y == self.selected_index
            self._select(event.y)
            if again:
                self._open_song_menu()

    def on_resize(self, event: Resize) -> None:
        super().on_resize(event)
        self.set_class(event.size.width < 90, "-library-narrow")
        self.call_after_refresh(self._scroll_to_selection)

    # -- the line above the list, and the keys ---------------------------------

    def _say(self, message: str, *, bad: bool = False) -> None:
        """Show a message until the user goes on."""

        self._note = (message, bad)
        self._show_status()

    def _show_status(self) -> None:
        message, bad = self._note
        if not message:
            message = next(reversed(self._progress.values()), "") or self._summary()
        status = self.query_one("#library-status", Static)
        status.update(message)
        status.set_class(bad, "-error")

    def _summary(self) -> str:
        if self.view is View.NEW and self.ticked:
            return f"{len(self.ticked)} ticked"
        if self._query:
            return _songs(len(self.rows)) if self.rows else ""
        if self.view is View.NEW and self.report is not None and self.report.skipped:
            return f"{_songs(len(self.report.skipped))} could not be compared. See m."
        return ""

    def keys(self) -> Keys:
        keys: list[tuple[str, str]] = []
        if self.view is View.NEW and self.updates:
            chosen = len(self._chosen_updates())
            if chosen:
                keys.append(("u", f"Update {chosen}" if self.ticked else f"Update all {chosen}"))
            keys.append(("Space", "Tick"))
        elif self.selected_track is not None and _has_lyrics(self.selected_track):
            keys.append(("y", "Lyrics"))
        if self.rows:
            keys.append(("Enter", "More for this song"))
        return (*keys, ("Tab", "Next list"), ("/", "Search"), ("m", "More"))

    def more_options(self) -> Sequence[tuple[str, str, Callable[[], None]]]:
        options: list[tuple[str, str, Callable[[], None]]] = []
        if self.view is View.NEW and self.report is not None and new_lyrics.unchecked(self.report):
            options.append(("c", "Songs that could not be compared", self._show_unchecked))
        return (
            *options,
            ("u", "Find lyrics for songs without them", lambda: self._look_for_lyrics(None)),
            ("f", "Find songs you don't have", self._open_missing_library),
            ("v", "Check every file for problems", lambda: self.refresh_snapshot(verify=True)),
            ("o", "Go back to a backup", self._open_backups),
            ("e", "Lyrics in rmpc", self._check_rmpc),
        )

    def on_key(self, event: Key) -> None:
        if isinstance(self.app.focused, Input):
            return
        page = max(1, self.query_one("#library-tracks-scroll", VerticalScroll).size.height - 1)
        moves = {
            "down": self.selected_index + 1, "j": self.selected_index + 1,
            "up": self.selected_index - 1, "k": self.selected_index - 1,
            "pagedown": self.selected_index + page, "pageup": self.selected_index - page,
            "home": 0, "end": len(self.rows) - 1,
        }
        if event.key in moves:
            self._select(moves[event.key])
        elif event.key == "enter":
            self._open_song_menu()
        elif event.key == "y":
            self._show_lyrics()
        elif event.key == "space" and self.view is View.NEW:
            self._tick()
        elif event.key == "u" and self.view is View.NEW:
            self._ask_update(self._chosen_updates())
        elif event.key == "escape" and self.query_one("#library-query", Input).value:
            self.query_one("#library-query", Input).value = ""
        else:
            return
        event.prevent_default()
        event.stop()

    # -- one song ------------------------------------------------------------

    def _show_details(self) -> None:
        song = self.selected
        panel = self.query_one("#library-details", Static)
        self.query_one("#library-details-scroll", VerticalScroll).scroll_home(animate=False, immediate=True)
        if self._details_timer is not None:
            self._details_timer.stop()
        # An empty panel would only be a grey block.
        self.query_one("#library-details-scroll").set_class(song is None, "-empty")
        colors = self.app.theme_variables
        if isinstance(song, LyricsUpdate):
            panel.update(new_lyrics.describe(song, colors))
            return
        if song is None:
            panel.update("")
            return
        details = self._details.get(str(song.catalogue_id))
        head = Text().append(song.title, "bold")
        about = (details.era if details is not None else None, song.album, track_length(song), song.media_format)
        head.append("\n" + " · ".join(filter(None, about)), colors["faint"])
        hit = self._lyric_hits.get(song.reference)
        if hit is not None:
            head.append(f"\n\n“{hit.matching_line}”", colors["tint"])
        problem, advice = _problem(song), _advice(song)
        if problem:
            head.append(f"\n\n{problem}", colors["bad"])
        if advice:
            head.append(f"\n\n{advice}")
        head.append("\n")
        panel.update(Group(head, fields_table(self._fields(song, details), colors["faint"])))
        if details is None and song.catalogue_id is not None:
            self._details_timer = self.set_timer(_DETAILS_DELAY, lambda: self._load_details(song))

    def _fields(self, track: LibraryTrack, details: SongDetails | None) -> list[tuple[str, str | None]]:
        site = main_fields(details) if details is not None else [("Artists", track.artist)]
        return [
            ("Lyrics", _lyrics_label(track)),
            ("On the site", _site_name(track)),
            # The file's own lyrics and album count here.
            *(field for field in site if field[0] not in {"Lyrics", "Album"}),
        ]

    def _load_details(self, track: LibraryTrack) -> None:
        key = str(track.catalogue_id)

        def done(details: SongDetails | None, _error: str | None) -> None:
            # Without an answer the panel simply keeps what the file says.
            if details is None:
                return
            self._details[key] = details
            if self.selected_track is not None and str(self.selected_track.catalogue_id) == key:
                self._show_details()
                if isinstance(self._window, SongInfoDialog):
                    self._window.show(self._info_fields(self.selected_track))

        self._run("details", lambda: self._details_provider(self.settings, track.catalogue_id), done)

    def _open_song_menu(self) -> None:
        song, track = self.selected, self.selected_track
        if song is None or track is None:
            return
        options = []
        if isinstance(song, LyricsUpdate):
            options.append(("u", "Update only this song"))
            if self.has_class("-library-narrow"):
                options.append(("d", "What is new"))
        if _has_lyrics(track):
            options.append(("y", "Lyrics"))
        options.append(("i", "Song info"))
        if not isinstance(song, LyricsUpdate):
            options.append(("u", "Get the lyrics from the site"))
        options.append(("c", "Choose which song this is"))
        self.app.push_screen(MenuDialog(song.title, options), self._song_menu_chosen)

    def _song_menu_chosen(self, key: str | None) -> None:
        song, track = self.selected, self.selected_track
        if key is None or song is None or track is None:
            return
        if key == "y":
            self._show_lyrics()
        elif key == "i":
            self._show_info(track)
        elif key == "c":
            self._choose_match(track)
        elif isinstance(song, LyricsUpdate):
            if key == "u":
                self._ask_update((song,))
            else:
                text = new_lyrics.describe(song, self.app.theme_variables).plain
                self.app.push_screen(LyricsDialog(song.title, text.split("\n", 1)[-1].strip()))
        else:
            self._look_for_lyrics(track)

    def _open_window(self, window: ModalNote) -> None:
        self._window = window
        self.app.push_screen(window, self._window_closed)

    def _window_closed(self, _result: None) -> None:
        self._window = None

    def _show_lyrics(self) -> None:
        track = self.selected_track
        if track is None:
            return
        window = LyricsDialog(track.title, "Loading…")

        def done(lyrics: tuple[LocalLyricLine, ...] | None, error: str | None) -> None:
            if self._window is window:
                window.show(
                    f"The lyrics could not be read: {error}" if lyrics is None
                    else _lyrics_text(lyrics) or "This song has no lyrics yet."
                )

        self._open_window(window)
        self._run("lyrics", lambda: self._lyrics_reader(track.path), done)

    def _info_fields(self, track: LibraryTrack) -> list[tuple[str, str | None]]:
        details = self._details.get(str(track.catalogue_id))
        site = {label: value for label, value in basic_fields(details)} if details is not None else {}
        return [
            ("Problem", _problem(track)),
            ("Also called", site.get("Also called")),
            ("Era", site.get("Era")),
            ("Category", site.get("Category")),
            ("Album", track.album),
            ("Length", track_length(track)),
            *self._fields(track, details),
            *(long_fields(details) if details is not None else ()),
            ("Your file", str(track.path)),
            (".lrc file", str(track.lrc_path) if track.lrc_status is LibraryLrcStatus.PRESENT else "None"),
            ("Notes", track.warning),
            ("Site ID", str(track.catalogue_id) if track.catalogue_id is not None else None),
        ]

    def _show_info(self, track: LibraryTrack) -> None:
        self._open_window(SongInfoDialog(track.title, self._info_fields(track)))
        if track.catalogue_id is not None and str(track.catalogue_id) not in self._details:
            self._load_details(track)

    # -- new lyrics on the site ------------------------------------------------

    def open_view(self, name: str) -> None:
        """Show one list, for example because its card on Home was opened."""

        view = {"new": View.NEW, "no-lyrics": View.NO_LYRICS}.get(name, View.ALL)
        if not self.is_mounted or self.snapshot is None:
            self._opening = view
            return
        self._opening = None
        self.show_view(view if view is View.NEW or self._counts()[view] else View.ALL)

    def take_report(self, report: LyricsUpdateReport | None) -> None:
        """Use a comparison that Home already made, or None to forget the last one."""

        if "check" in self.jobs or "apply" in self.jobs:
            return
        self.report = report
        self.updates = report.actionable if report is not None else ()
        self.ticked &= {update.reference for update in self.updates}
        if self.is_mounted:
            self._show_views()
            if self.view is View.NEW:
                self._filter()

    def _check_updates(self) -> None:
        if "check" in self.jobs or "apply" in self.jobs:
            return
        if self.snapshot is None:
            self._say("One moment, your songs are still being read.")
            return
        snapshot = self.snapshot

        def check() -> LyricsUpdateReport | None:
            return run_check(
                self._update_check_provider, self.settings, snapshot,
                lambda stage, index, total: self._tell_progress(
                    "check", f"Comparing your lyrics with the site… {index} of {total}" if total
                    else "Comparing your lyrics with the site…",
                ),
                lambda: not self.app.is_running,
            )

        def done(report: LyricsUpdateReport | None, error: str | None) -> None:
            if report is None:
                self._say(f"The site could not be checked: {error}", bad=True)
                return
            self.report, self.updates = report, report.actionable
            save_news(self.settings, sum(update.preselected for update in self.updates))
            self.ticked &= {update.reference for update in self.updates}
            self._show_views()
            if self.view is View.NEW:
                self._filter()
            if report.warnings:
                self._say(" ".join(report.warnings), bad=True)

        self._run("check", check, done, "Comparing your lyrics with the site…")

    def _chosen_updates(self) -> tuple[LyricsUpdate, ...]:
        """The ticked songs, or all. Word for word lyrics are only taken when ticked."""

        if self.ticked:
            return tuple(update for update in self.updates if update.reference in self.ticked)
        return tuple(update for update in self.updates if update.preselected)

    def _tick(self) -> None:
        reference = self.selected_reference
        if reference is None:
            return
        self.ticked ^= {reference}
        self.query_one("#library-tracks", RowList).refresh()
        self._select(self.selected_index + 1)
        self._show_status()
        self.show_keys()

    def _ask_update(self, chosen: tuple[LyricsUpdate, ...]) -> None:
        if not chosen:
            if self.updates:
                self._say("Tick the songs you want with Space first.")
            return
        if self.writing:
            self._say("One moment, lyrics are still being written.")
            return
        what = f"“{chosen[0].title}”" if len(chosen) == 1 else _songs(len(chosen))
        self.app.push_screen(
            ConfirmDialog(
                f"Update the lyrics of {what}?",
                "They are replaced by the lyrics on the site. Your files are backed up first."
                + new_lyrics.own_warning(chosen),
                confirm="Update", answer=chosen,
            ),
            self._update_answered,
        )

    def _update_answered(self, chosen: tuple[LyricsUpdate, ...] | None) -> None:
        if chosen is None or self.writing:
            return

        def write() -> LyricsApplyResult:
            return self._update_apply_provider(
                self.settings, chosen,
                progress=lambda _stage, index, total: self._tell_progress("apply", f"Updating lyrics… {index} of {total}"),
            )

        self._run("apply", write, self._updates_written, "Updating lyrics…")

    def _updates_written(self, result: LyricsApplyResult | None, error: str | None) -> None:
        if result is None:
            self._say(f"The lyrics could not be updated: {error}", bad=True)
            return
        written = {item.path for item in result.items if item.updated}
        self.updates = tuple(update for update in self.updates if update.path not in written)
        save_news(self.settings, sum(update.preselected for update in self.updates), checked=False)
        self.ticked &= {update.reference for update in self.updates}
        self._show_views()
        self._filter()
        message = " · ".join((new_lyrics.result_message(result), *result.warnings))
        self._say(message, bad=bool(result.failed))
        if written:
            self.refresh_snapshot(message)

    def _show_unchecked(self) -> None:
        if self.report is not None:
            self.app.push_screen(LyricsDialog("Songs that could not be compared", new_lyrics.unchecked(self.report)))

    # -- lyrics for songs that miss them -----------------------------------------

    def _look_for_lyrics(self, track: LibraryTrack | None) -> None:
        """Look on the site for one song, or for every song. Nothing is written yet."""

        if self.snapshot is None or self.writing:
            self._say("One moment, 999 is still busy with your songs.")
            return
        if track is not None:
            options: dict[str, Any] = {"refresh": True, "selected_paths": (track.path,)}
        else:
            # Files with good lyrics that 999 does not recognise stay as they are.
            options = {"protected_paths": tuple(
                song.path for song in self.snapshot.tracks
                if song.fully_covered and song.match_status is LibraryMatchStatus.UNMATCHED
            )}

        def done(plan: LibrarySyncPlan | None, error: str | None) -> None:
            if plan is None:
                self._say(f"The site could not be checked: {error}", bad=True)
                return
            self._note_unavailable_matches(plan)
            if plan.ready_files:
                self._open_when_here(lambda: self.app.push_screen(MaintenanceDialog(plan), self._maintenance_answered))
            else:
                self._say(*_nothing_found(plan, one=track is not None))

        self._run("look", lambda: self._preview_provider(self.settings, **options), done, "Looking for lyrics on the site…")

    def _note_unavailable_matches(self, plan: LibrarySyncPlan) -> None:
        """Mark songs whose chosen entry is gone from the site."""

        gone = {
            item.path for item in plan.tracks
            if item.identity_locked and "manually selected catalogue recording is unavailable" in (item.error or "").casefold()
        }
        marker = "The song you chose for this file is no longer on the site."
        if gone and self.snapshot is not None:
            self._show_snapshot(replace(self.snapshot, tracks=tuple(
                replace(track, warning=" ".join(filter(None, (track.warning, marker))))
                if track.path in gone and marker not in (track.warning or "") else track
                for track in self.snapshot.tracks
            )))

    def _maintenance_answered(self, plan: LibrarySyncPlan | None) -> None:
        if plan is None or self.writing:
            return
        written = 0

        def progress(event: SyncEvent) -> None:
            nonlocal written
            if event.kind in {SyncEventKind.TRACK_COMPLETED, SyncEventKind.TRACK_FAILED}:
                written += 1
                self._tell_progress("maintain", f"Updating lyrics… {written} of {plan.ready_files}")

        def done(result: LibrarySyncResult | None, error: str | None) -> None:
            if result is None:
                self._say(f"The lyrics could not be updated: {error}", bad=True)
                return
            message = f"Updated the lyrics of {_songs(result.updated_files)}"
            if result.failed_files:
                message += f" · {result.failed_files} could not be updated"
            self.refresh_snapshot(" · ".join((message, *result.warnings[:1])))

        self._run("maintain", lambda: self._execution_provider(plan, progress=progress), done, "Updating lyrics…")

    # -- which song a file is ----------------------------------------------------

    def _choose_match(self, track: LibraryTrack) -> None:
        def chosen(choice: ManualMatchChoice | None) -> None:
            if choice is not None and "match" not in self.jobs:
                self._run("match", lambda: self._manual_identity_provider(
                    self.settings, track, song_id=choice.song_id, api_name=choice.api_name,
                ), done, "Saving your choice…")

        def done(result: ManualIdentityResult | None, error: str | None) -> None:
            if result is None:
                self._say(f"Your choice was not saved: {error}", bad=True)
            else:
                self.refresh_snapshot(f"Saved: this file is {result.api_name}.")

        self.app.push_screen(ManualMatchDialog(self.settings, track, self._manual_search_provider), chosen)

    def _open_missing_library(self) -> None:
        if self.snapshot is None:
            self._say("One moment, your songs are still being read.")
            return
        self.app.push_screen(MissingLibraryDialog(
            self.settings,
            self.snapshot,
            report_provider=self._missing_library_provider,
            queue_plan_provider=self._queue_plan_provider,
            queue_add_provider=self._queue_add_provider,
        ))

    # -- backups and rmpc --------------------------------------------------------

    def _open_backups(self) -> None:
        def done(records: tuple[BackupRecord, ...] | None, error: str | None) -> None:
            if records is None:
                self._say(f"The backups could not be read: {error}", bad=True)
            else:
                self._open_when_here(lambda: self.app.push_screen(BackupBrowser(records), chosen))

        def chosen(answer: tuple[str, tuple[BackupRecord, ...]] | None) -> None:
            if answer is None:
                return
            action, records = answer
            if action == "delete":
                self.app.push_screen(DeleteBackupsDialog(records), self._delete_backups)
            else:
                self.app.push_screen(RestoreDialog(records[0]), self._restore)

        if "backups" not in self.jobs:
            self._run("backups", self._backup_provider, done, "Reading the backups…")

    def _delete_backups(self, records: tuple[BackupRecord, ...] | None) -> None:
        if records is None:
            return

        def delete() -> int:
            freed = 0
            for record in records:
                size = record.size
                delete_backup(record)
                freed += size
            return freed

        def done(freed: int | None, error: str | None) -> None:
            if freed is None:
                self._say(f"Not everything could be deleted: {error}", bad=True)
            else:
                many = f"{len(records)} backups" if len(records) != 1 else "The backup"
                self._say(f"{many} deleted, {format_size(freed)} freed.")

        self._run("delete-backups", delete, done, "Deleting…")

    def _restore(self, record: BackupRecord | None) -> None:
        if record is None:
            return
        if self.writing:
            self._say("One moment, lyrics are still being written.")
            return
        lyrics = lrc_note(record) if record.full_copies else ""
        expected = record.file_count

        def done(count: int | None, error: str | None) -> None:
            if count is None:
                self._say(f"The backup could not be put back: {error}", bad=True)
            else:
                # What the site has is new again for these files.
                self.report, self.updates = None, ()
                self.ticked.clear()
                left = expected - count
                what = f"{_songs(count)}{lyrics}" if lyrics or record.full_copies else f"the lyrics of {_songs(count)}"
                self.refresh_snapshot(f"Put back {what}." + (
                    f" {_songs(left)} left alone: moved, or cut since then." if left > 0 else ""
                ))

        self._run(
            "restore", lambda: self._restore_provider(record.path, Path(self.settings.music_dir)), done,
            "Putting the backup back…",
        )

    def _check_rmpc(self) -> None:
        def done(snapshot: SettingsSnapshot | None, error: str | None) -> None:
            if snapshot is None:
                self._say(f"rmpc could not be checked: {error}", bad=True)
            else:
                self._open_when_here(lambda: self.app.push_screen(RmpcDialog(snapshot), self._set_up_rmpc))

        if "rmpc" not in self.jobs:
            self._run("rmpc", lambda: self._rmpc_status_provider(self.settings), done, "Checking rmpc…")

    def _set_up_rmpc(self, snapshot: SettingsSnapshot | None) -> None:
        if snapshot is None:
            return

        def done(backup: Path | None, error: str | None) -> None:
            if error is not None:
                self._say(f"rmpc was not set up: {error}", bad=True)
            else:
                self._say(f"rmpc is set up. Its old configuration is in {backup}")

        self._run(
            "rmpc-setup",
            lambda: self._rmpc_setup_provider(snapshot.rmpc.config_path, Path(self.settings.music_dir)),
            done, "Setting up rmpc…",
        )


ModalNote = LyricsDialog | SongInfoDialog


def _songs(count: int) -> str:
    return f"{count:,} song{'s' if count != 1 else ''}"


def _belongs(track: LibraryTrack, view: View) -> bool:
    if view is View.NO_LYRICS:
        return track.lyric_status is LibraryLyricStatus.NONE
    if view is View.PLAIN:
        return track.lyric_status is LibraryLyricStatus.PLAIN and not track.fully_covered
    if view is View.UNKNOWN:
        return track.match_status is LibraryMatchStatus.UNMATCHED
    if view is View.PROBLEM:
        return _problem(track) is not None
    return True


def _problem(track: LibraryTrack) -> str | None:
    """What is wrong with the file, or None."""

    error = (track.verification_error or "").casefold()
    if track.state_status is LibraryStateStatus.INVALID:
        return track.warning or "999's notes about this file are damaged."
    if error and not error.startswith("no embedded ") and error != "no managed lyrics frame":
        return f"The file could not be read: {track.verification_error}"
    if track.lrc_status is LibraryLrcStatus.INVALID:
        return "The .lrc file is damaged."
    if track.lrc_status is LibraryLrcStatus.MISSING and track.lyric_status is not LibraryLyricStatus.NONE:
        return "The .lrc file is missing."
    return None


def _has_lyrics(track: LibraryTrack) -> bool:
    return track.lyric_status is not LibraryLyricStatus.NONE or track.lrc_status is LibraryLrcStatus.PRESENT


def _exception(track: LibraryTrack) -> str:
    """The words beside a title. Songs that are fine get none."""

    if _problem(track) is not None:
        missing = track.lrc_status is LibraryLrcStatus.MISSING and track.state_status is not LibraryStateStatus.INVALID
        return "No .lrc file" if missing else "Problem"
    if track.match_status is LibraryMatchStatus.UNMATCHED:
        return "Not recognised"
    if track.lyric_status is LibraryLyricStatus.NONE:
        return "No lyrics"
    if _belongs(track, View.PLAIN):
        return "Without timing"
    return ""


def _advice(track: LibraryTrack) -> str | None:
    if track.match_status is LibraryMatchStatus.UNMATCHED:
        return "999 does not know which song this is. Press Enter, then c, to choose it."
    if _exception(track):
        return "Press Enter, then u, to get the lyrics from the site."
    return None


def _lyrics_label(track: LibraryTrack) -> str:
    if track.lyric_status is LibraryLyricStatus.NONE:
        return "Only in the .lrc file" if track.lrc_status is LibraryLrcStatus.PRESENT else "None"
    # FLAC and M4A files keep the timing in the .lrc file alone.
    synced = track.lyric_status is LibraryLyricStatus.SYNCED or track.fully_covered
    return "Synced" if synced else "Plain, without timing"


def _site_name(track: LibraryTrack) -> str | None:
    if track.matched_title is None:
        return None
    if track.identity_locked:
        return f"{track.matched_title}, chosen by you"
    return track.matched_title if track.matched_title.casefold() != track.title.casefold() else None


def _lyrics_text(lyrics: tuple[LocalLyricLine, ...]) -> str:
    """One version of the lyrics: the .lrc file, else the timed ones, else the plain ones."""

    for wanted in (
        lambda line: line.source == "lrc",
        lambda line: line.timestamp_ms is not None,
        lambda line: True,
    ):
        if chosen := [line.text for line in lyrics if wanted(line)]:
            return "\n".join(chosen)
    return ""


def _sync_message(result: LibraryIndexSyncResult) -> tuple[str, bool]:
    parts = [
        f"{count} {label}" for count, label in (
            (result.new, "new"), (result.changed, "changed"), (result.removed, "removed"),
            (result.identified, "recognised"), (result.failed, "could not be checked"),
        ) if count
    ]
    if result.error:
        return " · ".join((result.error, *parts)), True
    return " · ".join(parts) or "Nothing new in your music folder.", bool(result.failed)


def _nothing_found(plan: LibrarySyncPlan, *, one: bool) -> tuple[str]:
    if not one:
        missed = plan.no_lyrics_files + plan.unresolved_files + plan.analysis_failures
        return (f"Nothing to add. {_songs(missed)} could not get lyrics." if missed else "Every song has its lyrics.",)
    error = next((item.error for item in plan.tracks if item.error), None)
    if plan.analysis_failures:
        return (f"The song could not be checked: {error or 'Unknown error'}",)
    if plan.unresolved_files:
        return ("999 does not know which song this is. Press Enter, then c, to choose it.",)
    return ("The site has no lyrics for this song." if plan.no_lyrics_files else "The lyrics are the same as on the site.",)
