from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from textual import work
from textual.app import App
from textual.binding import Binding
from textual.color import Color
from textual.events import AppFocus
from textual.message import Message
from textual.notifications import SeverityLevel
from textual.screen import ModalScreen

from ..api.client import get_cover_art
from ..backup.manager import BackupRecord, list_backups, restore_backup
from ..library.scanner import walk_music
from ..playback import AudioPlayer, MpvPlayer
from ..rmpc.integration import patch_rmpc_config
from ..services.acquisition_queue import QueueSnapshot, get_queue_snapshot
from ..services.catalogue import (
    CatalogueFilterMetadata,
    CataloguePage,
    SongDetails,
    get_catalogue_filters,
    get_song_details_by_id,
    search_catalogue_page,
)
from ..services.download_queue import (
    DownloadExecutionResult,
    DownloadQueueSnapshot,
    QueueAddResult,
    QueueBatchAddResult,
    add_batch_to_download_queue,
    execute_selected_download,
    execute_selected_retry,
    remove_queue_item,
    clear_download_queue,
    clear_completed_history,
    plan_download_all,
    execute_download_all,
    plan_download_execution,
    plan_download_retry,
    plan_queue_batch_additions,
    project_download_queue,
    recover_interrupted_downloads,
)
from ..services.download_runner import DownloadFinished, DownloadRunner
from ..services.library_status import LibrarySnapshot, LibraryStatus, get_library_snapshot, get_library_status
from ..services.library_index_sync import LibraryIndexSyncResult, sync_library_index
from ..services.lyrics_search import LyricsSearchIndex, build_lyrics_search_index
from ..services.lyrics_updates import (
    LyricsApplyResult,
    LyricsUpdateReport,
    apply_lyrics_updates,
    check_lyrics_updates,
)
from ..services.session_media import plan_session_queue_additions, session_media_for_result
from ..services.preview import PreviewPlayer, PreviewSnapshot, PreviewTrack, load_timeline
from ..services.queue_additions import QueueResult, queue_song, was_added
from ..services.missing_library import MissingLibraryReport, get_missing_library
from ..services.manual_identity import (
    ManualIdentityResult,
    set_manual_identity,
)
from ..services.library_sync import (
    LibrarySyncPlan,
    LibrarySyncResult,
    execute_library_sync_preview,
    get_library_sync_preview,
)
from ..services.settings_snapshot import SettingsSnapshot, get_settings_snapshot
from .dialogs import MenuDialog
from .palette import THEMES, from_terminal, theme
from .terminal_colors import ask_terminal
from .player_bar import PlayerBar
from .screens.base import HubScreen, NavigationItem
from .screens.browse import BrowseScreen
from ..config.edit import save_option
from ..services.lyrics_news import save_news
from .screens.home import HomeScreen
from .screens.downloads import DownloadsScreen
from .screens.library import LibraryScreen
from .screens.library_dialogs import MissingLibraryDialog
from .screens.settings import SettingsScreen
from .help import HelpScreen

LibraryStatusProvider = Callable[[Any], LibraryStatus]
QueueSnapshotProvider = Callable[[], QueueSnapshot]
DownloadQueueProvider = Callable[[], DownloadQueueSnapshot]
QueuePlanProvider = Callable[..., QueueAddResult | QueueBatchAddResult]
QueueAddProvider = Callable[..., QueueAddResult | QueueBatchAddResult]
DownloadPlanProvider = Callable[..., DownloadExecutionResult]
DownloadExecutionProvider = Callable[..., DownloadExecutionResult]
CatalogueSearchProvider = Callable[..., CataloguePage]
CatalogueDetailsProvider = Callable[..., SongDetails | None]
CatalogueFiltersProvider = Callable[..., CatalogueFilterMetadata]
LibrarySnapshotProvider = Callable[[Any], LibrarySnapshot]
LibraryIndexSyncProvider = Callable[..., LibraryIndexSyncResult]
LyricsSearchProvider = Callable[..., LyricsSearchIndex]
ManualIdentityProvider = Callable[..., ManualIdentityResult]
LibraryPreviewProvider = Callable[[Any], LibrarySyncPlan]
LibraryExecutionProvider = Callable[..., LibrarySyncResult]
SettingsSnapshotProvider = Callable[[Any], SettingsSnapshot]
MissingLibraryProvider = Callable[..., MissingLibraryReport]
CoverArtProvider = Callable[..., Any]


def _default_cover_art(settings: Any, media_path: str) -> Any:
    return get_cover_art(settings, media_path)


def _default_preview_player() -> AudioPlayer:
    return MpvPlayer()


class PreviewQueued(Message):
    """The song that was playing went to Downloads, or could not."""

    def __init__(self, track: PreviewTrack, result: QueueResult | None, error: str | None = None) -> None:
        self.track = track
        self.result = result
        self.error = error
        super().__init__()


class PreviewChanged(Message):
    """The preview player has news. Sent from its background thread."""


class MusicFolderSeen(Message):
    """Which files are in the music folder now. Sent from a background thread."""

    def __init__(self, files: frozenset[Path]) -> None:
        self.files = files
        super().__init__()


class DownloadsChanged(Message):
    """The running download got further. Sent from its background thread."""


class DownloadsFinished(Message):
    """The running download ended. Sent from its background thread."""

    def __init__(self, finished: DownloadFinished) -> None:
        self.finished = finished
        super().__init__()


_SEEK_SECONDS = 5
_STYLESHEET = Path(__file__).with_name("app.tcss")


class JuiceLyricsApp(App[None]):
    """The 999 terminal application."""

    TITLE = "999"
    SUB_TITLE = "Juice WRLD Music Hub"

    BINDINGS = [
        Binding("1", "show_section('home')", "Home", show=False),
        Binding("2", "show_section('browse')", "Browse", show=False),
        Binding("3", "show_section('library')", "Library", show=False),
        Binding("4", "show_section('downloads')", "Downloads", show=False),
        Binding("5", "show_section('settings')", "Settings", show=False),
        Binding("r", "refresh_active", "Refresh", show=False),
        Binding("question_mark", "show_help", "Help", show=False, priority=True),
        Binding("q", "quit", "Quit", show=False),
        Binding("m", "more", "More", show=False),
        Binding("p", "player('toggle')", "Pause or resume", show=False),
        Binding("left", "player('back')", "Back", show=False),
        Binding("right", "player('forward')", "Forward", show=False),
        Binding("escape", "player('stop')", "Close the player", show=False),
    ]

    def _get_dom_base(self):
        """Keep application-level queries scoped to the visible section."""

        return self.screen

    CSS = _STYLESHEET.read_text(encoding="utf-8")

    def __init__(
        self,
        settings: Any,
        *,
        library_status_provider: LibraryStatusProvider = get_library_status,
        queue_snapshot_provider: QueueSnapshotProvider = get_queue_snapshot,
        catalogue_search_provider: CatalogueSearchProvider = search_catalogue_page,
        catalogue_details_provider: CatalogueDetailsProvider = get_song_details_by_id,
        catalogue_filters_provider: CatalogueFiltersProvider = get_catalogue_filters,
        downloads_queue_provider: DownloadQueueProvider | None = None,
        queue_plan_provider: QueuePlanProvider = plan_queue_batch_additions,
        queue_add_provider: QueueAddProvider = add_batch_to_download_queue,
        session_media_provider: Callable[..., Any] | None = session_media_for_result,
        session_plan_provider: Callable[..., Any] | None = plan_session_queue_additions,
        download_plan_provider: DownloadPlanProvider = plan_download_execution,
        download_execution_provider: DownloadExecutionProvider = execute_selected_download,
        download_retry_plan_provider: Callable[..., Any] = plan_download_retry,
        download_retry_execution_provider: Callable[..., Any] = execute_selected_retry,
        queue_remove_provider: Callable[..., Any] = remove_queue_item,
        queue_clear_provider: Callable[..., Any] = clear_download_queue,
        queue_history_provider: Callable[..., Any] = clear_completed_history,
        download_all_plan_provider: Callable[..., Any] = plan_download_all,
        download_all_execution_provider: Callable[..., Any] = execute_download_all,
        library_snapshot_provider: LibrarySnapshotProvider = get_library_snapshot,
        library_index_sync_provider: LibraryIndexSyncProvider = sync_library_index,
        lyrics_search_provider: LyricsSearchProvider = build_lyrics_search_index,
        manual_identity_provider: ManualIdentityProvider = set_manual_identity,
        lyrics_check_provider: Callable[..., LyricsUpdateReport] = check_lyrics_updates,
        lyrics_apply_provider: Callable[..., LyricsApplyResult] = apply_lyrics_updates,
        library_preview_provider: LibraryPreviewProvider = get_library_sync_preview,
        library_execution_provider: LibraryExecutionProvider = execute_library_sync_preview,
        missing_library_provider: MissingLibraryProvider = get_missing_library,
        backup_provider: Callable[[], tuple[BackupRecord, ...]] = list_backups,
        restore_provider: Callable[[Any, Any], int] = restore_backup,
        rmpc_setup_provider: Callable[[Any, Any], Any] = patch_rmpc_config,
        settings_snapshot_provider: SettingsSnapshotProvider = get_settings_snapshot,
        settings_saver: Callable[[str, object], None] = save_option,
        cover_art_provider: CoverArtProvider | None = _default_cover_art,
        preview_player_factory: Callable[[], AudioPlayer] = _default_preview_player,
        terminal_colors: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        for fixed in THEMES:
            self.register_theme(fixed)
        self.theme = "999-light" if settings.colors == "light" else "999-dark"
        if settings.colors == "terminal" and (colors := from_terminal(terminal_colors or {})) is not None:
            dark = Color.parse(colors["on_tint"]).brightness < 0.5
            self.register_theme(theme("999-terminal", colors, dark=dark))
            self.theme = "999-terminal"
        self.settings = settings
        self.library_status_provider = library_status_provider
        self.queue_snapshot_provider = queue_snapshot_provider
        self.catalogue_search_provider = catalogue_search_provider
        self.catalogue_details_provider = catalogue_details_provider
        self.catalogue_filters_provider = catalogue_filters_provider
        source_downloads_provider = downloads_queue_provider or queue_snapshot_provider

        def normalized_downloads_provider() -> DownloadQueueSnapshot:
            snapshot = source_downloads_provider()
            if isinstance(snapshot, QueueSnapshot):
                return project_download_queue(snapshot)
            return snapshot

        self.downloads_queue_provider = normalized_downloads_provider
        self.queue_plan_provider = queue_plan_provider
        self.queue_add_provider = queue_add_provider
        self.session_media_provider = session_media_provider
        self.session_plan_provider = session_plan_provider
        self.download_plan_provider = download_plan_provider
        self.download_execution_provider = download_execution_provider
        self.download_retry_plan_provider = download_retry_plan_provider
        self.download_retry_execution_provider = download_retry_execution_provider
        self.queue_remove_provider = queue_remove_provider
        self.queue_clear_provider = queue_clear_provider
        self.queue_history_provider = queue_history_provider
        self.download_all_plan_provider = download_all_plan_provider
        self.download_all_execution_provider = download_all_execution_provider
        self.download_runner: DownloadRunner | None = None
        self._download_news_waiting = False
        self.library_snapshot_provider = library_snapshot_provider
        self.library_index_sync_provider = library_index_sync_provider
        self.lyrics_search_provider = lyrics_search_provider
        self.manual_identity_provider = manual_identity_provider
        self.lyrics_check_provider = lyrics_check_provider
        self.lyrics_apply_provider = lyrics_apply_provider
        self.library_preview_provider = library_preview_provider
        self.library_execution_provider = library_execution_provider
        self.missing_library_provider = missing_library_provider
        self.backup_provider = backup_provider
        self.restore_provider = restore_provider
        self.rmpc_setup_provider = rmpc_setup_provider
        self.settings_snapshot_provider = settings_snapshot_provider
        self.settings_saver = settings_saver
        self._previous_section = "home"
        self.cover_art_provider = cover_art_provider
        self._quit_after_download = False
        self.preview = PreviewPlayer(
            self._preview_news,
            player_factory=preview_player_factory,
            lyrics_loader=lambda track: load_timeline(
                self.settings, track, details_provider=self.catalogue_details_provider
            ),
        )
        self._queueing_track: PreviewTrack | None = None
        self._download_position = 0
        self._music_files: frozenset[Path] | None = None
        self._preview_news_waiting = False
        self._preview_track: PreviewTrack | None = None

    def on_mount(self) -> None:
        # Without this Textual would paint over the terminal's own background.
        self.ansi_color = self.theme == "999-terminal"
        self.download_runner = DownloadRunner(
            self.settings,
            plan_one=self.download_plan_provider,
            execute_one=self.download_execution_provider,
            plan_retry=self.download_retry_plan_provider,
            execute_retry=self.download_retry_execution_provider,
            plan_all=self.download_all_plan_provider,
            execute_all=self.download_all_execution_provider,
            on_progress=self._download_news,
            on_finished=lambda finished: self.post_message(DownloadsFinished(finished)),
        )
        self.install_screen(
            HomeScreen(
                self.settings,
                library_status_provider=self.library_status_provider,
                library_snapshot_provider=self.library_snapshot_provider,
                queue_provider=self.downloads_queue_provider,
                lyrics_check_provider=self.lyrics_check_provider,
            ),
            "home",
        )
        self.install_screen(
            BrowseScreen(
                self.settings,
                search_provider=self.catalogue_search_provider,
                downloads_provider=self.downloads_queue_provider,
                details_provider=self.catalogue_details_provider,
                filters_provider=self.catalogue_filters_provider,
                queue_plan_provider=self.queue_plan_provider,
                queue_add_provider=self.queue_add_provider,
                session_media_provider=self.session_media_provider,
                session_plan_provider=self.session_plan_provider,
                cover_art_provider=self.cover_art_provider,
            ),
            "browse",
        )
        self.install_screen(
            LibraryScreen(
                self.settings,
                snapshot_provider=self.library_snapshot_provider,
                index_sync_provider=self.library_index_sync_provider,
                preview_provider=self.library_preview_provider,
                execution_provider=self.library_execution_provider,
                backup_provider=self.backup_provider,
                restore_provider=self.restore_provider,
                rmpc_status_provider=self.settings_snapshot_provider,
                rmpc_setup_provider=self.rmpc_setup_provider,
                manual_search_provider=self.catalogue_search_provider,
                catalogue_details_provider=self.catalogue_details_provider,
                manual_identity_provider=self.manual_identity_provider,
                missing_library_provider=self.missing_library_provider,
                queue_plan_provider=self.queue_plan_provider,
                queue_add_provider=self.queue_add_provider,
                lyrics_search_provider=self.lyrics_search_provider,
                update_check_provider=self.lyrics_check_provider,
                update_apply_provider=self.lyrics_apply_provider,
            ),
            "library",
        )
        self.install_screen(
            DownloadsScreen(
                self.settings,
                queue_provider=self.downloads_queue_provider,
                runner=self.download_runner,
                remove_provider=self.queue_remove_provider,
                clear_provider=self.queue_clear_provider,
                history_provider=self.queue_history_provider,
                batch_plan_provider=self.download_all_plan_provider,
                details_provider=self.catalogue_details_provider,
            ),
            "downloads",
        )
        self.install_screen(
            SettingsScreen(
                self.settings,
                snapshot_provider=self.settings_snapshot_provider,
                saver=self.settings_saver,
            ),
            "settings",
        )
        self.push_screen("home")
        self._look_at_music_folder()

    def action_show_section(self, section: str) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        if self.screen.name == section:
            return
        if self._hub_screen is not None:
            self._previous_section = self._hub_screen.section
        self.switch_screen(section)
        self._look_at_music_folder()

    def on_app_focus(self, event: AppFocus) -> None:
        # The user may have deleted or moved songs in another window.
        self._look_at_music_folder()

    @work(thread=True, exclusive=True, group="music-folder", exit_on_error=False)
    def _look_at_music_folder(self) -> None:
        """See whether songs came or went outside 999. Only lists names, so it is quick."""

        self.post_message(MusicFolderSeen(frozenset(walk_music(Path(self.settings.music_dir).expanduser()))))

    def on_music_folder_seen(self, event: MusicFolderSeen) -> None:
        library = self._library_screen
        if self.download_runner.running or library.writing or "sync" in library.jobs:
            return  # 999 is busy with the folder itself. The next look compares again.
        changed = self._music_files is not None and event.files != self._music_files
        self._music_files = event.files
        if changed:
            self.invalidate_library_views()

    def action_back(self) -> None:
        """Leave Settings for the section the user came from."""

        self.action_show_section(self._previous_section)

    def search_songs(self, query: str) -> None:
        self.action_show_section("browse")
        self._browse_screen.search_for(query)

    def open_library(self, view: str) -> None:
        self.action_show_section("library")
        self._library_screen.open_view(view)

    def lyrics_checked(self, report: LyricsUpdateReport) -> None:
        """Home compared the lyrics with the site. Library can use the same answer."""

        save_news(self.settings, sum(update.preselected for update in report.actionable))
        self._library_screen.take_report(report)

    def why_folder_must_stay(self) -> str:
        """Why the music folder cannot change right now, or nothing."""

        if self.download_runner.running:
            return "Songs are downloading to this folder. Try again when they are done."
        if self._library_screen.writing:
            return "Lyrics are being written in this folder. Try again in a moment."
        return ""

    def setting_changed(self, key: str) -> None:
        """Let the sections use a setting that was just changed."""

        if key == "music_dir":
            self.invalidate_library_views()
        if key in {"music_dir", "word_lyrics"}:
            self._library_screen.take_report(None)

    def action_quit(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        if self._library_screen.writing:
            self.notify("Lyrics are being written. Press q again in a moment.")
            return
        # The download thread outlives the window, so quitting at once would
        # leave the terminal hanging until the whole queue had finished.
        if self._quit_after_download or not self.download_runner.stop_after_current():
            self.exit()
            return
        self._quit_after_download = True
        self.notify(
            "Finishing the current song, then closing. The rest stay queued. "
            "Press q again to close the window now.",
            timeout=30,
        )

    def _download_news(self) -> None:
        # Runs on the download thread for every piece of a file. One waiting
        # message is enough, because the handler reads the newest state.
        if not self._download_news_waiting:
            self._download_news_waiting = True
            self.post_message(DownloadsChanged())

    def on_downloads_changed(self, event: DownloadsChanged) -> None:
        self._download_news_waiting = False
        position = self.download_runner.activity.position
        if position > self._download_position > 0:
            # A song just finished, so its clock becomes a tick.
            self._browse_screen.invalidate_owned()
        self._download_position = position
        self._show_downloading()
        self._downloads_screen.downloads_changed()
        self._home_screen.show_download()

    def on_downloads_finished(self, event: DownloadsFinished) -> None:
        if event.finished.library_changed:
            self.invalidate_library_views()
        if self._quit_after_download:
            self.exit()
            return
        self._show_downloading()
        self._downloads_screen.download_finished(event.finished)
        self._home_screen.invalidate_queue()
        if event.finished.message and self._hub_screen is not self._downloads_screen:
            hint = " · 4 to see why" if event.finished.failed else ""
            self.notify(event.finished.message + hint, severity="warning" if hint or not event.finished.ok else "information")

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
    ) -> None:
        """Say it in the frame of the section instead of in a pop-up."""

        screen = self._hub_screen
        if screen is None:
            super().notify(message, title=title, severity=severity, timeout=timeout)
        else:
            screen.say(message, bad=severity != "information", seconds=timeout or 4)

    def _show_downloading(self) -> None:
        if self._hub_screen is not None:
            self._hub_screen.show_downloading()

    @property
    def _hub_screen(self) -> HubScreen | None:
        """The section the user is in, also while a window is open over it."""

        return next((screen for screen in self.screen_stack if isinstance(screen, HubScreen)), None)

    def start_downloads(self, added: QueueResult) -> None:
        """Download songs that were just added to the queue, unless they should wait."""

        self._downloads_screen.invalidate_snapshot()
        if not self.settings.start_downloads:
            return
        self.download_runner.add(added.queue_references)
        self._show_downloading()

    def start_waiting(self, songs: list[tuple[str, str]]) -> bool:
        """Download songs that were queued for later."""

        started = self.download_runner.start_waiting(songs)
        self._show_downloading()
        return started

    def queue_changed(self) -> None:
        self._downloads_screen.invalidate_snapshot()

    @property
    def _browse_screen(self) -> BrowseScreen:
        screen = self.get_screen("browse")
        assert isinstance(screen, BrowseScreen)
        return screen

    @property
    def _library_screen(self) -> LibraryScreen:
        screen = self.get_screen("library")
        assert isinstance(screen, LibraryScreen)
        return screen

    @property
    def _home_screen(self) -> HomeScreen:
        screen = self.get_screen("home")
        assert isinstance(screen, HomeScreen)
        return screen

    @property
    def _downloads_screen(self) -> DownloadsScreen:
        screen = self.get_screen("downloads")
        assert isinstance(screen, DownloadsScreen)
        return screen

    def invalidate_library_views(self) -> None:
        for name in ("home", "library"):
            screen = self.get_screen(name)
            invalidate = getattr(screen, "invalidate_snapshot", None)
            if callable(invalidate):
                invalidate()
        self._browse_screen.invalidate_owned()

    def action_refresh_active(self) -> None:
        refresh_library = getattr(self.screen, "action_refresh_library", None)
        if callable(refresh_library):
            refresh_library()
            return
        refresh = getattr(self.screen, "refresh_snapshot", None)
        if callable(refresh):
            refresh()
        else:
            self.notify(f"{self.screen.title or 'This section'} has no data to refresh yet.")

    def action_show_help(self) -> None:
        if not isinstance(self.screen, ModalScreen) or isinstance(
            self.screen, MissingLibraryDialog
        ):
            hub = self._hub_screen
            self.push_screen(HelpScreen(hub.section if hub is not None else ""))

    def _more_options(self) -> Sequence[tuple[str, str, Callable[[], None]]]:
        return self._hub_screen.more_options() if self._hub_screen is not None else ()

    def action_more(self) -> None:
        """Things that are needed now and then, so they have no key of their own."""

        if isinstance(self.screen, ModalScreen):
            return
        # What only this section can do comes first.
        options = [(key, label) for key, label, _ in self._more_options()]
        track = self.preview.snapshot.track
        if track is not None:
            options += [("n", "Play the next song"), ("b", "Play the previous song")]
            if track.result is not None:
                options.append(("a", "Download the playing song"))
            options.append(("x", "Close the player"))
        options.append(("r", "Refresh this page"))
        if self._hub_screen is None or self._hub_screen.section != "settings":
            options.append(("s", "Settings"))
        options += [("h", "Help"), ("q", "Quit")]
        self.push_screen(MenuDialog("More", options), self._more_chosen)

    def _more_chosen(self, key: str | None) -> None:
        actions: dict[str, Callable[[], None]] = {
            "n": lambda: self.action_player("next"),
            "b": lambda: self.action_player("previous"),
            "a": lambda: self.action_player("queue"),
            "x": lambda: self.action_player("stop"),
            "r": self.action_refresh_active,
            "s": lambda: self.action_show_section("settings"),
            "h": self.action_show_help,
            "q": self.action_quit,
            **{option: action for option, _, action in self._more_options()},
        }
        if key is not None:
            actions[key]()

    def action_player(self, command: str) -> None:
        if command == "toggle":
            self.preview.toggle()
        elif command == "stop":
            self.preview.stop()
        elif command == "back":
            self.preview.seek_by(-_SEEK_SECONDS)
        elif command == "forward":
            self.preview.seek_by(_SEEK_SECONDS)
        elif command == "next":
            if not self.preview.next() and self.preview.snapshot.track is not None:
                self.notify("No next song in this list.")
        elif command == "previous":
            if not self.preview.previous() and self.preview.snapshot.track is not None:
                self.notify("No previous song in this list.")
        elif command == "queue":
            self._queue_playing_song()

    def _queue_playing_song(self) -> None:
        track = self.preview.snapshot.track
        if track is None or track.result is None or self._queueing_track is not None:
            return
        self._queueing_track = track
        self._add_playing_song(track)

    @work(thread=True, group="preview-queue", exit_on_error=False)
    def _add_playing_song(self, track: PreviewTrack) -> None:
        try:
            result = queue_song(
                self.settings,
                track.result,
                media_planner=self.queue_plan_provider,
                session_planner=self.session_plan_provider,
                adder=self.queue_add_provider,
            )
            self.post_message(PreviewQueued(track, result))
        except Exception as exc:
            self.post_message(PreviewQueued(track, None, str(exc) or type(exc).__name__))

    def on_preview_queued(self, event: PreviewQueued) -> None:
        self._queueing_track = None
        if event.result is None:
            self.notify(f"Could not add {event.track.title}: {event.error}", severity="error")
            return
        if was_added(event.result):
            self.start_downloads(event.result)
            started = self.settings.start_downloads
            self.notify(f"Downloading {event.track.title}" if started else f"{event.track.title} waits in Downloads")
        else:
            self.notify(f"{event.track.title}: {event.result.message}", severity="warning")

    def _show_player(self) -> None:
        for screen in self.screen_stack:
            if isinstance(screen, HubScreen):
                screen.show_player()

    def on_player_bar_pressed(self, event: PlayerBar.Pressed) -> None:
        self.action_player(event.action)

    def on_player_bar_jumped(self, event: PlayerBar.Jumped) -> None:
        self.preview.seek_to(event.seconds)

    def _preview_news(self, snapshot: PreviewSnapshot) -> None:
        # Runs on the player's thread, many times a second. One waiting message
        # is enough, because the handler reads the newest state.
        if not self._preview_news_waiting:
            self._preview_news_waiting = True
            self.post_message(PreviewChanged())

    def on_preview_changed(self, event: PreviewChanged) -> None:
        self._preview_news_waiting = False
        track = self.preview.snapshot.track
        changed, self._preview_track = track != self._preview_track, track
        self._show_player()
        if changed:
            browse = self.get_screen("browse")
            if isinstance(browse, BrowseScreen):
                browse.playing_changed()

    def on_unmount(self) -> None:
        self.preview.close()
        if self.download_runner is not None:
            self.download_runner.stop_after_current()

    def on_navigation_item_activated(self, event: NavigationItem.Activated) -> None:
        self.action_show_section(event.item.section)


def run_tui(settings: Any) -> int:
    """Run the interactive application and return a CLI-compatible exit code."""

    recover_interrupted_downloads()
    JuiceLyricsApp(settings, terminal_colors=ask_terminal()).run()
    return 0
