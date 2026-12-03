from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import shutil
import subprocess
from typing import Any

from rich.color import Color
from rich.style import Style
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Container
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Static
from textual.worker import Worker, WorkerState

CoverArtProvider = Callable[..., Path]

PILLOW_HINT = (
    "Install Pillow to preview covers here, for example:\n"
    "  pipx inject juice-wrld-lyrics Pillow"
)


def render_cover(path: Path, width: int, height: int) -> Text | None:
    """Draw an image with half-block characters, or return None without Pillow.

    Pillow is optional so the app stays light. Each terminal cell shows two
    vertical pixels: the upper one as the foreground and the lower one as the
    background colour of ``▀``.
    """

    try:
        from PIL import Image
    except ImportError:
        return None
    width = max(4, width)
    height = max(2, height)
    with Image.open(path) as image:
        image = image.convert("RGB")
        source_width, source_height = image.size
        if not source_width or not source_height:
            return None
        # Terminal cells are about twice as tall as wide; half blocks cancel that out.
        scale = min(width / source_width, (height * 2) / source_height)
        target = (max(1, round(source_width * scale)), max(2, round(source_height * scale)))
        image = image.resize(target)
        pixels = image.load()
        columns, rows = image.size
    text = Text(no_wrap=True, overflow="crop")
    for y in range(0, rows - 1, 2):
        for x in range(columns):
            top = pixels[x, y]
            bottom = pixels[x, y + 1]
            text.append(
                "▀",
                Style(color=Color.from_rgb(*top), bgcolor=Color.from_rgb(*bottom)),
            )
        text.append("\n")
    text.rstrip()
    return text


def open_externally(path: Path) -> str | None:
    """Open a file with the desktop's default viewer; return an error message on failure."""

    opener = shutil.which("xdg-open")
    if opener is None:
        return "xdg-open is not installed"
    try:
        subprocess.Popen(
            [opener, str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        return str(exc) or type(exc).__name__
    return None


@dataclass(frozen=True, slots=True)
class CoverOutcome:
    path: Path | None = None
    preview: Text | None = None
    error: str | None = None


class CoverArtDialog(ModalScreen[None]):
    """Fetch one song's cover art on request and show it without blocking the app."""

    def __init__(
        self,
        settings: Any,
        title: str,
        media_path: str,
        provider: CoverArtProvider,
        *,
        opener: Callable[[Path], str | None] = open_externally,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.song_title = title
        self.media_path = media_path
        self._provider = provider
        self._opener = opener
        self._worker: Worker[CoverOutcome] | None = None
        self.outcome: CoverOutcome | None = None

    def compose(self) -> ComposeResult:
        with Container(id="cover-dialog"):
            yield Static(self.song_title, id="cover-title", markup=False)
            yield Static("Loading cover art…", id="cover-image", markup=False)
            yield Static("", id="cover-status", markup=False)
            yield Static("o Open in image viewer   Esc Close", id="cover-footer", markup=False)

    def on_mount(self) -> None:
        self._worker = self._load()

    def _preview_size(self) -> tuple[int, int]:
        width = max(8, min(48, self.size.width - 12))
        height = max(4, min(24, self.size.height - 12))
        return width, height

    @work(thread=True, exclusive=True, group="cover-art", exit_on_error=False)
    def _load(self) -> CoverOutcome:
        try:
            path = self._provider(self.settings, self.media_path)
        except Exception as exc:
            return CoverOutcome(error=str(exc) or type(exc).__name__)
        try:
            preview = render_cover(path, *self._preview_size())
        except Exception:
            preview = None
        return CoverOutcome(path=path, preview=preview)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._worker:
            return
        if event.state is WorkerState.SUCCESS:
            self._apply(event.worker.result)
        elif event.state is WorkerState.ERROR:
            self._apply(CoverOutcome(error="Cover art could not be loaded"))

    def _apply(self, outcome: CoverOutcome) -> None:
        self.outcome = outcome
        image = self.query_one("#cover-image", Static)
        status = self.query_one("#cover-status", Static)
        if outcome.error or outcome.path is None:
            image.update("No cover art to show.")
            status.update(outcome.error or "Unknown error")
            return
        if outcome.preview is not None:
            image.update(outcome.preview)
            status.update(f"Saved in cache: {outcome.path}")
        else:
            image.update(f"Cover art saved:\n{outcome.path}\n\n{PILLOW_HINT}")
            status.update("Press o to open it in your image viewer.")

    def on_key(self, event: Key) -> None:
        if event.key in {"escape", "q", "c", "enter"}:
            self.dismiss(None)
        elif event.key == "o":
            if self.outcome is None or self.outcome.path is None:
                self.query_one("#cover-status", Static).update("Nothing to open yet.")
            else:
                failure = self._opener(self.outcome.path)
                self.query_one("#cover-status", Static).update(
                    f"Could not open the viewer: {failure}" if failure else "Opened in your image viewer."
                )
        else:
            return
        event.prevent_default()
        event.stop()
