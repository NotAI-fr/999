"""Keep every automated test away from the user's real application data."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile


_REAL_HOME = Path.home()
_TEST_HOME = Path(tempfile.mkdtemp(prefix="999-tests-"))

# This runs while pytest loads conftest, before test modules import the package
# and freeze Path.home()/XDG-derived constants.
os.environ["HOME"] = str(_TEST_HOME)
os.environ["XDG_CONFIG_HOME"] = str(_TEST_HOME / ".config")
os.environ["XDG_CACHE_HOME"] = str(_TEST_HOME / ".cache")
os.environ["XDG_DATA_HOME"] = str(_TEST_HOME / ".local" / "share")


def pytest_sessionstart(session) -> None:
    if Path.home() == _REAL_HOME or Path.home() != _TEST_HOME:
        raise RuntimeError("Tests refused to run with the real HOME")


def pytest_sessionfinish(session, exitstatus) -> None:
    shutil.rmtree(_TEST_HOME, ignore_errors=True)


import pytest


@pytest.fixture(autouse=True)
def _offline_catalogue_extras(monkeypatch):
    """Home and the cover viewer must never reach the live API from tests."""

    import juice_lyrics.tui.app as tui_app
    from juice_lyrics.playback import PlayerUnavailable

    def offline(*args, **kwargs):
        raise RuntimeError("The catalogue API is offline in tests")

    monkeypatch.setattr(tui_app, "get_cover_art", offline)

    # Home would compare the lyrics with the site by itself once a day.
    monkeypatch.setattr("juice_lyrics.tui.screens.home.check_is_due", lambda settings, news: False)

    # Library would look up songs it does not know by itself.
    monkeypatch.setattr("juice_lyrics.tui.screens.library.needs_recognising", lambda settings, snapshot: False)

    def silent(*args, **kwargs):
        raise PlayerUnavailable("Audio is off in tests")

    monkeypatch.setattr(tui_app, "MpvPlayer", silent)


@pytest.fixture(autouse=True)
def _no_live_api(monkeypatch):
    """No test may reach juicewrldapi.com; tests that need responses patch urlopen."""

    from juice_lyrics.api import client

    def offline(request, timeout=None):
        raise RuntimeError("The catalogue API is offline in tests")

    monkeypatch.setattr(client, "urlopen", offline)
