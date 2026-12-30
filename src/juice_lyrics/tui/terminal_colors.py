"""Ask the terminal for its colours, so 999 can look like the rest of it."""

from __future__ import annotations

import os
import re
import select
import sys
import time

# Terminals that know none of this still answer the last question, so nothing
# has to wait for the time limit.
_QUESTIONS = "\x1b]10;?\x07\x1b]11;?\x07" + "".join(f"\x1b]4;{index};?\x07" for index in (1, 2, 4)) + "\x1b[c"
_LAST_ANSWER = re.compile(rb"\x1b\[\?[\d;]*c")
_COLOR = re.compile(rb"\x1b\](10|11|4;\d+);rgba?:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)")
_NAMES = {b"10": "foreground", b"11": "background", b"4;1": "red", b"4;2": "green", b"4;4": "blue"}
_PATIENCE = 0.5


def parse_answers(data: bytes) -> dict[str, str]:
    """The colours in a terminal's answers, as #rrggbb by name."""

    found = {}
    for which, *parts in _COLOR.findall(data):
        if which in _NAMES:
            # A part has one to four digits, and more digits mean finer steps.
            values = (round(int(part, 16) * 255 / (16 ** len(part) - 1)) for part in parts)
            found[_NAMES[which]] = "#" + "".join(f"{value:02x}" for value in values)
    return found


def ask_terminal() -> dict[str, str]:
    """The terminal's own colours. Empty when it does not tell them."""

    try:
        import termios
        import tty

        if not (sys.__stdin__ and sys.__stdin__.isatty()):
            return {}
        terminal = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except (ImportError, OSError, ValueError):
        return {}
    try:
        before = termios.tcgetattr(terminal)
        try:
            tty.setcbreak(terminal)
            os.write(terminal, _QUESTIONS.encode())
            data, until = b"", time.monotonic() + _PATIENCE
            while not _LAST_ANSWER.search(data):
                left = until - time.monotonic()
                if left <= 0 or not select.select([terminal], [], [], left)[0]:
                    break
                data += os.read(terminal, 4096)
            return parse_answers(data)
        finally:
            termios.tcsetattr(terminal, termios.TCSANOW, before)
    except (OSError, termios.error):
        return {}
    finally:
        os.close(terminal)
