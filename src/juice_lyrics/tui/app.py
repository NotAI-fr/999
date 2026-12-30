from __future__ import annotations

from collections.abc import Callable
from typing import Any

from textual import work
from textual.app import App
from textual.binding import Binding
from textual.message import Message
from textual.screen import ModalScreen

from ..api.client import get_cover_art
from ..backup.manager import BackupRecord, list_backups, restore_backup
from ..playback import AudioPlayer, MpvPlayer
from ..rmpc.integration import patch_rmpc_config
from ..services.acquisition_queue import QueueSnapshot, get_queue_snapshot
from ..services.catalogue import (
    CatalogueFilterMetadata,
    CataloguePage,
    CatalogueStats,
    SongDetails,
    get_catalogue_filters,
    get_catalogue_stats,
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
from ..services.library_status import LibrarySnapshot, LibraryStatus, get_library_snapshot, get_library_status
from ..services.library_identity import IdentityBackfillResult, backfill_catalogue_identities
from ..services.library_index_sync import LibraryIndexSyncResult, sync_library_index
from ..services.lyrics_search import LyricsSearchIndex, build_lyrics_search_index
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
from .player_bar import PlayerBar
from .screens.base import HubScreen, NavigationItem
from .screens.browse import BrowseScreen
from .screens.dashboard import DashboardScreen
from .screens.downloads import DownloadsScreen
from .screens.library import (
    LibraryScreen,
    MissingLibraryDialog,
)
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
LibraryIdentityProvider = Callable[..., IdentityBackfillResult]
LibraryIndexSyncProvider = Callable[..., LibraryIndexSyncResult]
LyricsSearchProvider = Callable[..., LyricsSearchIndex]
ManualIdentityProvider = Callable[..., ManualIdentityResult]
LibraryPreviewProvider = Callable[[Any], LibrarySyncPlan]
LibraryExecutionProvider = Callable[..., LibrarySyncResult]
SettingsSnapshotProvider = Callable[[Any], SettingsSnapshot]
MissingLibraryProvider = Callable[..., MissingLibraryReport]
CatalogueStatsProvider = Callable[..., CatalogueStats]
CoverArtProvider = Callable[..., Any]


def _default_catalogue_stats(settings: Any, *, refresh: bool = False) -> CatalogueStats:
    # Looked up at call time so tests can swap the network-backed function out.
    return get_catalogue_stats(settings, refresh=refresh)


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


_SEEK_SECONDS = 5


class JuiceLyricsApp(App[None]):
    """The 999 terminal application."""

    TITLE = "999"
    SUB_TITLE = "Juice WRLD Music Hub"

    BINDINGS = [
        Binding("1", "show_section('dashboard')", "Dashboard", show=False),
        Binding("2", "show_section('browse')", "Browse", show=False),
        Binding("3", "show_section('library')", "Library", show=False),
        Binding("4", "show_section('downloads')", "Downloads", show=False),
        Binding("5", "show_section('settings')", "Settings", show=False),
        Binding("r", "refresh_active", "Refresh", show=False),
        Binding("question_mark", "show_help", "Help", show=False, priority=True),
        Binding("q", "quit", "Quit", show=False),
        Binding("P", "player('toggle')", "Pause or resume", show=False),
        Binding("left_square_bracket", "player('back')", "Back", show=False),
        Binding("right_square_bracket", "player('forward')", "Forward", show=False),
        Binding("less_than_sign", "player('previous')", "Previous song", show=False),
        Binding("greater_than_sign", "player('next')", "Next song", show=False),
        Binding("plus", "player('queue')", "Add the playing song to Downloads", show=False),
        Binding("X", "player('stop')", "Close the player", show=False),
    ]

    def _get_dom_base(self):
        """Keep application-level queries scoped to the visible section."""

        return self.screen

    CSS = """
    Screen {
        background: transparent;
    }

    HelpScreen {
        align: center middle;
        background: transparent;
    }

    #help-dialog {
        width: 86;
        max-width: 96%;
        height: 88%;
        border: round ansi_cyan;
        background: transparent;
        padding: 0 2;
    }

    #help-title {
        height: 2;
        text-style: bold;
        color: ansi_blue;
    }

    #help-scroll {
        height: 1fr;
        background: transparent;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
    }

    #help-content {
        height: auto;
        background: transparent;
    }

    #help-footer {
        height: 1;
        text-style: dim;
    }

    #brand {
        height: 2;
        padding: 0 1;
        text-style: bold;
        border-bottom: solid ansi_cyan;
    }

    #primary-navigation {
        height: 3;
        padding: 0;
        align-horizontal: center;
    }

    #primary-navigation NavigationItem {
        width: auto;
        min-width: 12;
        height: 3;
        margin: 0 1;
        background: transparent;
        color: ansi_default;
        border: none;
        text-align: center;
        content-align: center middle;
    }

    #primary-navigation NavigationItem:hover {
        color: ansi_default;
        text-style: bold;
    }

    #primary-navigation NavigationItem.-current,
    #primary-navigation NavigationItem.-current:hover {
        color: ansi_blue;
        text-style: bold;
    }

    #screen-content {
        height: 1fr;
        padding: 0 2 1 2;
    }

    #screen-title {
        height: 2;
        text-style: bold;
    }

    #dashboard-hero {
        height: 4;
        margin-bottom: 1;
    }

    #dashboard-logo {
        width: 16;
        height: 3;
        margin-right: 3;
    }

    #dashboard-intro {
        height: 4;
    }

    #dashboard-tagline {
        height: 1;
    }

    #dashboard-actions {
        height: 3;
    }

    #dashboard-panels {
        layout: grid;
        grid-size: 2;
        grid-rows: auto;
        grid-gutter: 1 2;
        height: 1fr;
        overflow-y: auto;
    }

    #catalogue-panel {
        column-span: 2;
    }

    Screen.-dashboard-wide #dashboard-panels {
        grid-size: 3;
    }

    Screen.-dashboard-wide #catalogue-panel {
        column-span: 1;
    }

    Screen.-dashboard-compact #dashboard-hero {
        display: none;
    }

    .dashboard-panel {
        border: round ansi_cyan;
        padding: 1 2;
        height: auto;
        min-height: 12;
    }

    #cover-dialog {
        width: 60;
        max-width: 96%;
        height: auto;
        max-height: 92%;
        border: round ansi_cyan;
        background: transparent;
        padding: 0 2;
    }

    CoverArtDialog {
        align: center middle;
        background: transparent;
    }

    #cover-title {
        height: 2;
        text-style: bold;
    }

    #cover-image {
        height: auto;
    }

    #cover-status {
        height: auto;
        margin-top: 1;
        text-style: dim;
    }

    #cover-footer {
        height: 1;
        text-style: dim;
    }

    .panel-title {
        text-style: bold;
        height: 2;
    }

    .panel-error {
        color: ansi_red;
        height: auto;
    }

    #browse-controls {
        height: auto;
        layout: grid;
        grid-size: 4 1;
        grid-columns: 2fr 1fr 1fr 1fr;
        grid-rows: 4;
        grid-gutter: 0 1;
    }

    .browse-filter {
        height: 4;
    }

    #browse-controls Input,
    #browse-controls SelectCurrent,
    #library-controls Input,
    #library-controls SelectCurrent {
        background: transparent;
        color: ansi_default;
        border: tall ansi_default;
        background-tint: transparent;
        padding: 0 1;
    }

    #browse-controls Input:focus,
    #browse-controls Select:focus > SelectCurrent,
    #library-controls Input:focus,
    #library-controls Select:focus > SelectCurrent {
        background: transparent;
        border: tall ansi_blue;
        background-tint: transparent;
    }

    #browse-controls Select,
    #browse-controls SelectOverlay {
        background: transparent;
        color: ansi_default;
    }

    #browse-controls SelectOverlay {
        border: tall ansi_blue;
    }

    #browse-controls Input > .input--cursor,
    #library-controls Input > .input--cursor {
        background: ansi_blue;
        color: ansi_default;
        text-style: bold;
    }

    #browse-controls Input > .input--selection,
    #library-controls Input > .input--selection {
        background: ansi_blue;
        color: ansi_default;
    }

    #browse-controls SelectOverlay,
    #library-controls SelectOverlay,
    #browse-controls SelectOverlay OptionList,
    #library-controls SelectOverlay OptionList {
        background: transparent;
        background-tint: transparent;
        color: ansi_default;
    }

    #browse-controls SelectOverlay:focus,
    #library-controls SelectOverlay:focus,
    #browse-controls Select:focus > SelectCurrent,
    #library-controls Select:focus > SelectCurrent {
        background: transparent;
        background-tint: transparent;
        border: tall ansi_blue;
    }

    #browse-controls SelectCurrent Static#label,
    #library-controls SelectCurrent Static#label,
    #browse-controls SelectCurrent .arrow,
    #library-controls SelectCurrent .arrow {
        background: transparent;
        color: ansi_default;
    }

    #browse-controls .option-list--option-highlighted {
        background: transparent;
        color: ansi_blue;
        text-style: bold;
    }

    .filter-label {
        height: 1;
        text-style: dim;
    }

    #browse-status {
        height: 2;
        padding: 0 1;
    }

    #browse-status.-error {
        color: ansi_red;
    }

    #browse-main {
        height: 1fr;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 3fr 2fr;
        grid-gutter: 0 1;
    }

    .browse-panel {
        height: 1fr;
        border: round ansi_cyan;
        padding: 0 1;
    }

    #browse-results-scroll,
    #browse-details-scroll {
        height: 1fr;
        background: transparent;
    }

    #browse-results-scroll {
        overflow-y: scroll;
        overflow-x: hidden;
        scrollbar-size-vertical: 1;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
        scrollbar-corner-color: transparent;
    }

    #browse-results,
    #browse-details {
        height: auto;
        background: transparent;
    }

    #browse-pagination {
        height: 2;
        layout: grid;
        grid-size: 3 1;
        grid-columns: 14 1fr 10;
        padding: 0 1;
    }

    #browse-shortcuts {
        height: 1;
        padding: 0 1;
        color: ansi_default;
        text-style: dim;
        overflow: hidden;
        background: transparent;
    }

    #browse-pagination PaginationControl {
        width: 100%;
        height: 1;
        background: transparent;
        border: none;
        color: ansi_default;
        text-align: center;
    }

    #browse-pagination PaginationControl.-available {
        color: ansi_blue;
        text-style: bold;
    }

    #browse-pagination PaginationControl.-available:hover {
        background: transparent;
        text-style: bold;
    }

    #browse-pagination PaginationControl.-unavailable {
        color: ansi_default;
        text-style: dim;
    }

    #browse-page-position {
        height: 1;
        text-align: center;
        color: ansi_default;
    }

    QueueCleanupDialog,
    DownloadAllDialog {
        align: center middle;
        background: transparent;
    }

    MaintenanceDialog,
    BackupBrowser,
    RestoreDialog,
    RmpcDialog,
    ManualMatchDialog,
    LyricsSearchDialog,
    MissingLibraryDialog {
        align: center middle;
        background: transparent;
    }

    #library-dialog {
        width: 76;
        max-width: 92%;
        max-height: 88%;
        height: auto;
        padding: 1 2;
        border: round ansi_cyan;
        background: transparent;
    }

    #lyrics-search-dialog {
        width: 96;
        max-width: 96%;
        height: 84%;
        padding: 1 2;
        border: round ansi_cyan;
        background: transparent;
    }

    #lyrics-search-title {
        height: 2;
        text-style: bold;
        color: ansi_blue;
    }

    #lyrics-search-status,
    #lyrics-search-help {
        height: 2;
        text-style: dim;
    }

    #lyrics-search-query {
        height: 3;
        background: transparent;
        border: tall ansi_cyan;
    }

    #lyrics-search-query:focus {
        border: tall ansi_blue;
    }

    #lyrics-search-main {
        height: 1fr;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 3fr 2fr;
        grid-gutter: 0 1;
    }

    #lyrics-search-results-scroll,
    #lyrics-search-detail-scroll {
        height: 1fr;
        border: round ansi_cyan;
        padding: 0 1;
        background: transparent;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
    }

    #lyrics-search-results,
    #lyrics-search-detail {
        height: auto;
        background: transparent;
    }

    #manual-match-dialog {
        width: 82;
        max-width: 94%;
        height: 80%;
        padding: 1 2;
        border: round ansi_cyan;
        background: transparent;
    }

    #manual-match-context {
        height: 3;
    }

    #manual-match-query {
        height: 3;
        background: transparent;
        border: tall ansi_cyan;
    }

    #manual-match-query:focus {
        border: tall ansi_blue;
    }

    #manual-match-scroll {
        height: 1fr;
        background: transparent;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
    }

    #manual-match-results {
        height: auto;
        background: transparent;
    }











    #missing-library-dialog {
        width: 96;
        max-width: 96%;
        height: 84%;
        padding: 1 2;
        border: round ansi_cyan;
        background: transparent;
    }

    #missing-library-summary,
    #missing-library-help {
        height: 2;
        text-style: bold;
    }

    #missing-library-query {
        height: 3;
        background: transparent;
        border: tall ansi_cyan;
    }

    #missing-library-query:focus {
        border: tall ansi_blue;
    }

    #missing-library-main {
        height: 1fr;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 3fr 2fr;
        grid-gutter: 0 1;
    }

    #missing-library-list-scroll,
    #missing-library-detail-scroll {
        height: 1fr;
        border: round ansi_cyan;
        padding: 0 1;
        background: transparent;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
    }

    #missing-library-list,
    #missing-library-detail {
        height: auto;
        background: transparent;
    }





    #library-dialog-title {
        height: 2;
        text-style: bold;
        color: ansi_blue;
    }

    #library-dialog-body {
        height: auto;
    }

    #library-dialog-help {
        height: 2;
        text-style: dim;
    }

    #library-dialog-actions {
        height: 2;
        grid-size: 2 1;
        grid-columns: 1fr 1fr;
    }

    #library-dialog-actions LibraryDialogAction {
        background: transparent;
        border: none;
        color: ansi_blue;
        text-style: bold;
        text-align: center;
    }

    #download-confirm-dialog {
        width: 76;
        max-width: 92%;
        max-height: 88%;
        height: auto;
        padding: 1 2;
        border: round ansi_cyan;
        background: transparent;
    }

    #download-confirm-title {
        height: 2;
        text-style: bold;
        color: ansi_blue;
    }

    #download-confirm-body {
        height: auto;
    }

    #download-confirm-actions {
        height: 2;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 1fr 1fr;
    }

    #download-confirm-actions DownloadDialogAction {
        background: transparent;
        border: none;
        color: ansi_blue;
        text-style: bold;
        text-align: center;
    }

    #download-confirm-actions DownloadDialogAction:hover {
        background: transparent;
        text-style: bold;
    }

    #downloads-summary {
        height: 2;
        padding: 0 1;
        text-style: bold;
    }

    #downloads-status,
    #downloads-position {
        height: 2;
        padding: 0 1;
        overflow: hidden;
    }

    #downloads-status.-error {
        color: ansi_red;
    }

    #downloads-main {
        height: 1fr;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 2fr 3fr;
        grid-gutter: 0 1;
    }

    .downloads-panel {
        height: 1fr;
        border: round ansi_cyan;
        padding: 0 1;
    }

    #download-queue-scroll,
    #download-details-scroll {
        height: 1fr;
        overflow-y: scroll;
        overflow-x: hidden;
        background: transparent;
        scrollbar-size-vertical: 1;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
        scrollbar-corner-color: transparent;
    }

    #download-queue,
    #download-details {
        height: auto;
        background: transparent;
    }

    #library-summary {
        height: 2;
        padding: 0 1;
        text-style: bold;
    }

    #library-status,
    #library-preview,
    #library-position {
        height: 2;
        padding: 0 1;
    }

    #library-status.-error {
        color: ansi_red;
    }

    #library-controls {
        height: 4;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 2fr 1fr;
        grid-gutter: 0 1;
    }

    .library-filter {
        height: 4;
    }

    #library-controls Select,
    #library-controls SelectOverlay {
        background: transparent;
        color: ansi_default;
    }

    #library-controls SelectOverlay {
        border: tall ansi_blue;
    }

    #library-controls .option-list--option-highlighted {
        background: transparent;
        color: ansi_blue;
        text-style: bold;
    }

    #library-main {
        height: 1fr;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 3fr 2fr;
        grid-gutter: 0 1;
    }

    .library-panel {
        height: 1fr;
        border: round ansi_cyan;
        padding: 0 1;
    }

    #library-tracks-scroll,
    #library-details-scroll {
        height: 1fr;
        overflow-y: scroll;
        overflow-x: hidden;
        background: transparent;
        scrollbar-size-vertical: 1;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
        scrollbar-corner-color: transparent;
    }

    #library-tracks,
    #library-details {
        height: auto;
        background: transparent;
    }

    #settings-warning {
        height: 2;
        padding: 0 1;
        color: ansi_blue;
        text-style: bold;
    }

    #settings-status,
    #settings-position {
        height: 2;
        padding: 0 1;
    }

    #settings-status.-error {
        color: ansi_red;
    }

    #settings-scroll {
        height: 1fr;
        overflow-y: scroll;
        overflow-x: hidden;
        background: transparent;
        scrollbar-size-vertical: 1;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
        scrollbar-corner-color: transparent;
    }

    #settings-main {
        height: auto;
        layout: grid;
        grid-size: 2 2;
        grid-columns: 1fr 1fr;
        grid-gutter: 1 1;
    }

    .settings-panel {
        height: auto;
        min-height: 8;
        border: round ansi_cyan;
        padding: 0 1;
    }

    #settings-configuration,
    #settings-paths,
    #settings-integrations,
    #settings-capabilities {
        height: auto;
        background: transparent;
    }

    #settings-detail {
        height: auto;
        min-height: 3;
        margin-top: 1;
        border-top: solid ansi_cyan;
        padding: 0 1;
        background: transparent;
    }

    #placeholder-panel {
        border: round ansi_cyan;
        padding: 2 3;
        height: auto;
        max-width: 72;
    }

    #player-bar {
        height: 3;
        padding: 0 2;
        border-top: solid ansi_cyan;
        background: transparent;
    }

    #status-footer {
        height: 2;
        padding: 0 2;
        border-top: solid ansi_cyan;
        text-style: dim;
    }

    Screen.-narrow #primary-navigation NavigationItem {
        min-width: 7;
        margin: 0;
    }

    Screen.-narrow #dashboard-panels {
        grid-size: 1;
        overflow-y: auto;
    }

    Screen.-narrow #catalogue-panel {
        column-span: 1;
    }

    Screen.-narrow #screen-content {
        padding: 1;
    }

    Screen.-narrow #browse-controls {
        grid-size: 4 1;
        grid-columns: 3fr 2fr 2fr 2fr;
        grid-rows: 4;
    }

    Screen.-narrow #browse-main {
        grid-size: 1 2;
        grid-columns: 1fr;
        grid-rows: 2fr 1fr;
    }

    Screen.-narrow #browse-pagination {
        padding: 0;
    }

    Screen.-short #screen-title {
        display: none;
    }

    Screen.-short #browse-status,
    Screen.-short #browse-pagination,
    Screen.-short .browse-panel .panel-title {
        height: 1;
    }

    Screen.-downloads-narrow #downloads-main {
        grid-size: 1 2;
        grid-columns: 1fr;
        grid-rows: 2fr 1fr;
    }

    Screen.-downloads-narrow.-details-mode #downloads-main {
        grid-size: 1 1;
        grid-rows: 1fr;
    }

    Screen.-downloads-narrow.-details-mode #download-queue-panel {
        display: none;
    }

    Screen.-short #downloads-summary,
    Screen.-short #downloads-status,
    Screen.-short #downloads-position,
    Screen.-short .downloads-panel .panel-title {
        height: 1;
    }

    Screen.-library-narrow #library-main {
        grid-size: 1 1;
        grid-columns: 1fr;
        grid-rows: 1fr;
    }

    Screen.-library-narrow #library-details-panel {
        display: none;
    }

    Screen.-library-narrow.-details-mode #library-tracks-panel {
        display: none;
    }

    Screen.-library-narrow.-details-mode #library-details-panel {
        display: block;
    }

    Screen.-short #library-summary,
    Screen.-short #library-status,
    Screen.-short #library-preview,
    Screen.-short #library-position,
    Screen.-short .library-panel .panel-title {
        height: 1;
    }

    Screen.-library-compact #screen-title {
        display: none;
    }

    Screen.-library-compact #library-summary,
    Screen.-library-compact #library-status,
    Screen.-library-compact #library-preview,
    Screen.-library-compact #library-position,
    Screen.-library-compact .library-panel .panel-title {
        height: 1;
    }

    Screen.-settings-narrow #settings-main {
        grid-size: 1 4;
        grid-columns: 1fr;
    }

    Screen.-settings-compact #screen-title {
        display: none;
    }

    Screen.-settings-compact #settings-warning,
    Screen.-settings-compact #settings-status,
    Screen.-settings-compact #settings-position,
    Screen.-settings-compact .settings-panel .panel-title {
        height: 1;
    }
    """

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
        library_identity_provider: LibraryIdentityProvider = backfill_catalogue_identities,
        manual_identity_provider: ManualIdentityProvider = set_manual_identity,
        library_preview_provider: LibraryPreviewProvider = get_library_sync_preview,
        library_execution_provider: LibraryExecutionProvider = execute_library_sync_preview,
        missing_library_provider: MissingLibraryProvider = get_missing_library,
        backup_provider: Callable[[], tuple[BackupRecord, ...]] = list_backups,
        restore_provider: Callable[[Any, Any], int] = restore_backup,
        rmpc_setup_provider: Callable[[Any, Any], Any] = patch_rmpc_config,
        settings_snapshot_provider: SettingsSnapshotProvider = get_settings_snapshot,
        catalogue_stats_provider: CatalogueStatsProvider | None = _default_catalogue_stats,
        cover_art_provider: CoverArtProvider | None = _default_cover_art,
        preview_player_factory: Callable[[], AudioPlayer] = _default_preview_player,
    ) -> None:
        super().__init__(ansi_color=True)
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
        self.library_snapshot_provider = library_snapshot_provider
        self.library_index_sync_provider = library_index_sync_provider
        self.lyrics_search_provider = lyrics_search_provider
        self.library_identity_provider = library_identity_provider
        self.manual_identity_provider = manual_identity_provider
        self.library_preview_provider = library_preview_provider
        self.library_execution_provider = library_execution_provider
        self.missing_library_provider = missing_library_provider
        self.backup_provider = backup_provider
        self.restore_provider = restore_provider
        self.rmpc_setup_provider = rmpc_setup_provider
        self.settings_snapshot_provider = settings_snapshot_provider
        self.catalogue_stats_provider = catalogue_stats_provider
        self.cover_art_provider = cover_art_provider
        self._quit_after_download = False
        self.preview = PreviewPlayer(
            self._preview_news,
            player_factory=preview_player_factory,
            lyrics_loader=lambda track: load_timeline(
                self.settings, track, details_provider=self.catalogue_details_provider
            ),
        )
        self._queued_track: PreviewTrack | None = None
        self._queueing_track: PreviewTrack | None = None
        self._preview_news_waiting = False
        self._preview_track: PreviewTrack | None = None

    def on_mount(self) -> None:
        self.install_screen(
            DashboardScreen(
                self.settings,
                library_status_provider=self.library_status_provider,
                queue_snapshot_provider=self.queue_snapshot_provider,
                catalogue_stats_provider=self.catalogue_stats_provider,
            ),
            "dashboard",
        )
        self.install_screen(
            BrowseScreen(
                self.settings,
                search_provider=self.catalogue_search_provider,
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
                identity_provider=self.library_identity_provider,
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
            ),
            "library",
        )
        self.install_screen(
            DownloadsScreen(
                self.settings,
                queue_provider=self.downloads_queue_provider,
                plan_provider=self.download_plan_provider,
                execution_provider=self.download_execution_provider,
                retry_plan_provider=self.download_retry_plan_provider,
                retry_execution_provider=self.download_retry_execution_provider,
                remove_provider=self.queue_remove_provider,
                clear_provider=self.queue_clear_provider,
                history_provider=self.queue_history_provider,
                batch_plan_provider=self.download_all_plan_provider,
                batch_execution_provider=self.download_all_execution_provider,
            ),
            "downloads",
        )
        self.install_screen(
            SettingsScreen(
                self.settings,
                snapshot_provider=self.settings_snapshot_provider,
            ),
            "settings",
        )
        self.push_screen("dashboard")

    def action_show_section(self, section: str) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        if self.screen.name == section:
            return
        self.switch_screen(section)

    def action_quit(self) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        downloads = self.get_screen("downloads")
        if self._quit_after_download or not getattr(downloads, "downloading", False):
            self.exit()
            return
        # The download thread outlives the window, so quitting at once would
        # leave the terminal hanging until the whole queue had finished.
        self._quit_after_download = True
        downloads.stop_after_current()
        self.notify(
            "Finishing the current song, then closing. The rest stay queued. "
            "Press q again to close the window now.",
            timeout=30,
        )

    def download_finished(self) -> None:
        if self._quit_after_download:
            self.exit()

    def invalidate_download_queue(self) -> None:
        downloads = self.get_screen("downloads")
        invalidate = getattr(downloads, "invalidate_snapshot", None)
        if callable(invalidate):
            invalidate()

    def invalidate_library_views(self) -> None:
        for name in ("dashboard", "library"):
            screen = self.get_screen(name)
            invalidate = getattr(screen, "invalidate_snapshot", None)
            if callable(invalidate):
                invalidate()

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
            self.push_screen(HelpScreen())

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
                self.notify("No next song on this page of results.")
        elif command == "previous":
            if not self.preview.previous() and self.preview.snapshot.track is not None:
                self.notify("No previous song on this page of results.")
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
            self._queued_track = event.track
            self.invalidate_download_queue()
            self.notify(f"{event.track.title} added to Downloads. It has not started.")
        else:
            self.notify(f"{event.track.title}: {event.result.message}", severity="warning")
        self._show_player()

    @property
    def playing_song_queued(self) -> bool:
        return self._queued_track is not None and self._queued_track == self.preview.snapshot.track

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

    def on_navigation_item_activated(self, event: NavigationItem.Activated) -> None:
        self.action_show_section(event.item.section)


def run_tui(settings: Any) -> int:
    """Run the interactive application and return a CLI-compatible exit code."""

    recover_interrupted_downloads()
    JuiceLyricsApp(settings).run()
    return 0
