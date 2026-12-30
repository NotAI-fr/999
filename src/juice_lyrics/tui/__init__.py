"""The 999 Textual frontend."""

import os

# Textual waits this many milliseconds after Escape in case a longer key code
# follows. Its default of 100 makes closing a window feel slow. It is read when
# Textual is imported.
os.environ.setdefault("ESCDELAY", "25")

from .app import JuiceLyricsApp, run_tui  # noqa: E402

__all__ = ["JuiceLyricsApp", "run_tui"]
