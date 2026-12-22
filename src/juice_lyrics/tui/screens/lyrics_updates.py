"""Library-wide lyric update review: check, inspect the diff, apply a selection."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import work
from textual.containers import Container, Grid, VerticalScroll
from textual.events import Key
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Static
from textual.worker import Worker, WorkerState

from ...services.library_status import LibrarySnapshot
from ...services.lyrics_updates import (
    LyricsApplyResult,
    LyricsUpdate,
    LyricsUpdateKind,
    LyricsUpdateReport,
    apply_lyrics_updates,
    check_lyrics_updates,
)

LyricsUpdateCheckProvider = Callable[..., LyricsUpdateReport]
LyricsUpdateApplyProvider = Callable[..., LyricsApplyResult]

def _home(path: object) -> str:
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text.startswith(home + "/") else text


_KIND_LABEL = {
    LyricsUpdateKind.CHANGED: "changed",
    LyricsUpdateKind.TIMING: "timing",
    LyricsUpdateKind.ADDED: "added",
    LyricsUpdateKind.SYNCED: "now synced",
    LyricsUpdateKind.WORD_TIMED: "word-for-word (opt-in)",
}


class LyricsUpdatesDialog(ModalScreen[bool]):
    """Dismisses with ``True`` when files were written so the Library refreshes."""

    DEFAULT_CSS = """
    #lyrics-updates-dialog {
        width: 110;
        max-width: 96%;
        height: 86%;
        padding: 1 2;
        border: round ansi_cyan;
        background: transparent;
    }
    #lyrics-updates-title, #lyrics-updates-summary, #lyrics-updates-help {
        height: auto;
        text-style: bold;
    }
    #lyrics-updates-main {
        height: 1fr;
        layout: grid;
        grid-size: 2 1;
        grid-columns: 2fr 3fr;
        grid-gutter: 0 1;
    }
    #lyrics-updates-list-scroll, #lyrics-updates-detail-scroll {
        height: 1fr;
        border: round ansi_cyan;
        padding: 0 1;
        background: transparent;
        scrollbar-color: ansi_blue;
        scrollbar-background: transparent;
    }
    #lyrics-updates-list, #lyrics-updates-detail {
        height: auto;
        background: transparent;
    }
    """

    def __init__(
        self,
        settings: Any,
        snapshot: LibrarySnapshot | None = None,
        *,
        check_provider: LyricsUpdateCheckProvider = check_lyrics_updates,
        apply_provider: LyricsUpdateApplyProvider = apply_lyrics_updates,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.snapshot = snapshot
        self._check_provider = check_provider
        self._apply_provider = apply_provider
        self.report: LyricsUpdateReport | None = None
        self.updates: tuple[LyricsUpdate, ...] = ()
        self.selected: set[int] = set()
        self.index = 0
        self.busy = True
        self.confirming = False
        self.changed_files = False
        self._check_worker: Worker[LyricsUpdateReport] | None = None
        self._apply_worker: Worker[LyricsApplyResult] | None = None

    def compose(self) -> Iterable[Widget]:
        with Container(id="lyrics-updates-dialog"):
            yield Static("Lyric Updates", id="lyrics-updates-title")
            yield Static("Checking the catalogue for corrected lyrics…", id="lyrics-updates-summary", markup=False)
            with Grid(id="lyrics-updates-main"):
                with VerticalScroll(id="lyrics-updates-list-scroll"):
                    yield Static("Checking…", id="lyrics-updates-list", markup=False)
                with VerticalScroll(id="lyrics-updates-detail-scroll"):
                    yield Static(
                        "Songs are recognised by their site file name, or title and length. Nothing is changed until you apply.",
                        id="lyrics-updates-detail",
                        markup=False,
                    )
            yield Static(
                "↑/↓ Select · Space Toggle · a All/none · y Apply selected · s Skipped songs · Esc Close",
                id="lyrics-updates-help",
                markup=False,
            )

    def on_mount(self) -> None:
        self._check_worker = self._run_check()

    # -- workers -----------------------------------------------------------

    def _report_progress(self, stage: str, index: int, total: int) -> None:
        message = f"{stage} {index}/{total}…" if total else f"{stage}…"
        try:
            self.app.call_from_thread(self._set_summary, message)
        except Exception:
            pass

    @work(thread=True, exclusive=True, group="lyrics-updates-check", exit_on_error=False)
    def _run_check(self) -> LyricsUpdateReport:
        return self._check_provider(self.settings, snapshot=self.snapshot, progress=self._report_progress)

    @work(thread=True, exclusive=True, group="lyrics-updates-apply", exit_on_error=False)
    def _run_apply(self, chosen: tuple[LyricsUpdate, ...]) -> LyricsApplyResult:
        return self._apply_provider(self.settings, chosen, progress=self._report_progress)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is self._check_worker:
            if event.state is WorkerState.SUCCESS:
                self.report = event.worker.result
                self.updates = self.report.actionable
                # Word-for-word lyrics are listed but only written when picked.
                self.selected = {i for i, update in enumerate(self.updates) if update.preselected}
                self.busy = False
                self._render_view()
            elif event.state is WorkerState.ERROR:
                self.busy = False
                self._set_summary(f"Could not check for updates: {event.worker.error}")
                self.query_one("#lyrics-updates-list", Static).update("No files were changed.")
        elif event.worker is self._apply_worker:
            if event.state is WorkerState.SUCCESS:
                self._show_result(event.worker.result)
            elif event.state is WorkerState.ERROR:
                self.busy = False
                self._set_summary(f"Applying failed: {event.worker.error}")

    # -- rendering ---------------------------------------------------------

    def _set_summary(self, message: str) -> None:
        self.query_one("#lyrics-updates-summary", Static).update(message)

    def _render_view(self) -> None:
        report = self.report
        if report is None:
            return
        summary = report.summary
        if self.updates:
            summary += f" · {len(self.selected)} selected"
        if self.confirming:
            summary = f"Apply {len(self.selected)} update(s)? Originals are backed up first. y Confirm · n Cancel"
        self._set_summary(summary)
        list_widget = self.query_one("#lyrics-updates-list", Static)
        detail = self.query_one("#lyrics-updates-detail", Static)
        if not self.updates:
            list_widget.update("Everything is up to date.")
            problems = [
                f"{update.title}: {update.error}"
                for update in report.updates
                if update.kind in {LyricsUpdateKind.FAILED, LyricsUpdateKind.NOT_IN_CATALOGUE}
            ]
            detail.update("\n".join(["Not checked:", *problems]) if problems else "No lyric corrections found.")
            return
        lines = []
        for position, update in enumerate(self.updates):
            cursor = ">" if position == self.index else " "
            box = "[x]" if position in self.selected else "[ ]"
            lines.append(f"{cursor} {box} {update.title[:34]:34} {_KIND_LABEL.get(update.kind, '')}")
        list_widget.update(Text("\n".join(lines), no_wrap=True, overflow="ellipsis"))
        detail.update(self._detail_text(self.updates[self.index]))
        self.call_after_refresh(
            self.query_one("#lyrics-updates-list-scroll", VerticalScroll).scroll_to,
            y=self.index,
            animate=False,
            immediate=True,
        )

    def _show_skipped(self) -> None:
        report = self.report
        assert report is not None
        detail = self.query_one("#lyrics-updates-detail", Static)
        if not report.skipped:
            detail.update("No songs were skipped.")
            return
        text = Text()
        text.append(f"{len(report.skipped)} skipped: not recognised in the catalogue\n", style="bold")
        text.append("They are left alone so lyrics never go to the wrong song.\n\n", style="dim")
        for skipped in report.skipped:
            text.append(f"{skipped.reference}\n")
            text.append(f"  {skipped.reason}\n", style="dim")
        detail.update(text)
        self.query_one("#lyrics-updates-detail-scroll", VerticalScroll).scroll_home(animate=False)

    @staticmethod
    def _detail_text(update: LyricsUpdate) -> Text:
        text = Text()
        text.append(f"{update.title}\n", style="bold")
        text.append(f"{update.reference}\n")
        text.append(f"{update.summary}\n\n")
        if not update.diff and update.timing_changes:
            text.append("Same words; timestamps were corrected.\n")
        if update.kind is LyricsUpdateKind.WORD_TIMED:
            text.append(
                "The site has these lyrics with a timestamp for every word. Your .lrc already has the\n"
                "same lyrics line by line and is kept unless you select this (Space). Many players\n"
                "can't show word-for-word lyrics. Set word_lyrics = \"word\" in config.toml to always use them.\n"
            )
        for line in update.diff[:400]:
            style = "green" if line.startswith("+") else "red" if line.startswith("-") else "dim"
            text.append(line + "\n", style=style)
        if len(update.diff) > 400:
            text.append(f"… {len(update.diff) - 400} more line(s)\n", style="dim")
        return text

    def _show_result(self, result: LyricsApplyResult) -> None:
        self.busy = False
        self.confirming = False
        self.changed_files = self.changed_files or result.updated > 0
        applied = {item.path for item in result.items if item.updated}
        self.updates = tuple(update for update in self.updates if update.path not in applied)
        self.selected = set()
        self.index = min(self.index, max(0, len(self.updates) - 1))
        lines = [f"Updated {result.updated} · not updated {result.failed}"]
        if result.backup_path:
            lines.append(f"Originals backed up in {_home(result.backup_path)}")
        lines.extend(f"{'✓' if item.updated else '✗'} {item.path.name}: {item.message}" for item in result.items)
        lines.extend(result.warnings)
        if self.updates:
            self._render_view()
        else:
            self.query_one("#lyrics-updates-list", Static).update("All selected updates handled.")
        self._set_summary(lines[0] + (f" · {lines[1]}" if result.backup_path else ""))
        if result.backup_path:
            self.app.notify(
                f"Originals backed up in {_home(result.backup_path)} (restore from Library → x More → b Backups).",
                timeout=12,
            )
        self.query_one("#lyrics-updates-detail", Static).update("\n".join(lines))

    # -- keys ----------------------------------------------------------------

    def on_key(self, event: Key) -> None:
        key = event.key
        if self.confirming:
            if key == "y":
                chosen = tuple(self.updates[position] for position in sorted(self.selected))
                self.busy = True
                self.confirming = False
                self._set_summary(f"Updating {len(chosen)} song(s)…")
                self._apply_worker = self._run_apply(chosen)
            elif key in {"n", "escape"}:
                self.confirming = False
                self._render_view()
            event.prevent_default()
            event.stop()
            return
        if key in {"escape", "q"} and self._apply_worker is not None and not self._apply_worker.is_finished:
            self.app.notify("Still writing lyrics. You can close this when it finishes.")
        elif key in {"escape", "q"}:
            self.dismiss(self.changed_files)
        elif key == "question_mark":
            self.app.action_show_help()
        elif key == "s" and self.report is not None and not self.busy:
            self._show_skipped()
        elif self.busy or not self.updates:
            pass
        elif key in {"down", "j"}:
            self.index = min(len(self.updates) - 1, self.index + 1)
            self._render_view()
        elif key in {"up", "k"}:
            self.index = max(0, self.index - 1)
            self._render_view()
        elif key == "home":
            self.index = 0
            self._render_view()
        elif key == "end":
            self.index = len(self.updates) - 1
            self._render_view()
        elif key == "space":
            self.selected ^= {self.index}
            self._render_view()
        elif key == "a":
            # Word-for-word updates are never swept in by "all"; pick them with Space.
            everything = {i for i, update in enumerate(self.updates) if update.preselected}
            self.selected = set() if self.selected == everything else everything
            self._render_view()
        elif key in {"y", "enter"} and self.selected:
            self.confirming = True
            self._render_view()
        elif key in {"pagedown", "pageup"}:
            scroll = self.query_one("#lyrics-updates-detail-scroll", VerticalScroll)
            (scroll.scroll_page_down if key == "pagedown" else scroll.scroll_page_up)(animate=False)
        else:
            return
        event.prevent_default()
        event.stop()
