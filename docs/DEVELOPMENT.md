# Development Guide

## Baseline

The `main` branch contains the current product and moving development version.
`v2.0.0b5` is the current recommended beta release; `v2.0.0b4`, `v2.0.0b3`,
`v2.0.0b2` and `v2.0.0b1` remain available as fallbacks.
`v1.4.0-backend-complete` is an older stable tag.

Run:

```bash
pytest -q
```

The baseline test suite includes core parsing and rmpc configuration/LRC checks.

## Before changing architecture

Read:

1. `AGENTS.md`
2. `docs/PROJECT_STATE.md`
3. the relevant architecture, decision, or user document

Then inspect the current implementation and tests.

When working on acquisition, inspect the actual implementation before deciding which roadmap items are complete. Documentation records project intent and history; the current code and tests determine the actual implementation state.

## Change strategy

Prefer incremental, reviewable changes.

For large work:

1. refactor one responsibility
2. run tests
3. commit
4. implement the next responsibility
5. run tests again

Do not rewrite working behavior without a clear reason.

## Testing expectations

Do not make unit tests depend on the live Juice WRLD API.

`tests/test_playback_mpv.py` runs the real `mpv` against a local server, without
sound. Those tests are skipped where mpv is not installed; CI installs it.

Use fixed/mock API responses for deterministic tests.

New components should receive focused tests before being integrated into the main sync workflow.

## Packaging

The project uses `pyproject.toml` and exposes `999` as its primary console
script. `juice-lyrics` is a legacy compatibility alias; both entry points call
`juice_lyrics.cli:main`.

The distribution is `999` and XDG storage lives under `999`. Legacy
`juice-lyrics` folders are adopted by an in-place rename on first start. The
internal import package is still `juice_lyrics`.

Keep the runtime dependency set small.

### Experimental Textual interface

From the repository's editable installation, launch the TUI with:

```bash
.venv/bin/999
```

Use `command -v 999` before manual regression testing. A separately
installed pipx copy is a frozen package snapshot and does not follow this working
tree; reinstall it deliberately after a checkpoint or use the explicit `.venv`
command above.

For a pipx installation of `main` that does not depend on the checkout:

```bash
pipx uninstall 999
pipx install "git+https://github.com/NotAI-fr/999.git"
hash -r
command -v 999
999 --version
999 doctor
```

Use `pip install -e .` inside `.venv` for development. A local wheel can be
tested or installed with `pipx install --force /absolute/path/to/wheel.whl`.
Build release artifacts with `python -m build`; both the wheel and source
distribution must be clean-installed outside the repository before release.

The terminal interface has Home, Browse, Library, Downloads and Settings
screens. Its main journey is **Browse → `a` → done**: the song is added to the
durable queue and `DownloadRunner.add` starts it, without touching songs that
already waited there. The keys are listed in `tui/help.py`.

Rules for the screens:

- One letter means one thing everywhere. A new action goes in the Enter menu of
  its item or in `m` (More), not on a new key.
- Browse shows one list. It asks the API for the next page of 50 before the user
  reaches the end, and for the lyrics and session files of a song when the selection rests on it.
  Side panels show song data, never lyrics (owner's decision, 2026-12-30); `y`
  or the Enter menu opens the lyrics.
- `services/recording_sessions.py` joins a song with its `recording_session` entry
  by equal name and era. Different eras only join when the list is complete and
  the name occurs once. When unsure, both rows stay.
- Ticks are kept while the list grows and cleared when the search or a filter
  changes.
- Colours come from `tui/palette.py`, by name (`$block`, `$faint`). At startup
  `tui/terminal_colors.py` asks the terminal for its colours and the layers are
  mixed from them, on the terminal's own background. A terminal that does not
  answer gets the fixed dark set. Text must keep a contrast of 4.5 on every
  layer, which tests check.
- `app.notify` writes in the top line, or in the key line when the message is long.
  There are no pop-up notices.
- Lists use `RowList`, which draws only visible rows. Keep a key press under
  16 ms.

Downloads shows one block for the running song and one `RowList` with the groups
Needs you, Next, Waiting and Done (newest 50). `d` starts every eligible waiting
song or pauses after the running one, without a confirmation, because nothing is
lost either way. `a` starts or retries the selected song, `x` removes a waiting or
failed one. Clearing sits in `m`: a screen adds its own items there with
`more_options()`. These actions only change queue records and never delete music or
lyrics; a running download cannot be cancelled. The runner uses the existing
download, validation, lyric, LRC, state, backup and rmpc pipeline. A verified
finalized file may be reused, otherwise the resume or redownload path is used.
Song info for every list is built in `tui/song_info.py`.

Library (`tui/screens/library.py`) shows one `RowList` over the loaded snapshot. The
`View` tabs and the search filter it in memory; no key press reads the disk. Slow work
goes through `LibraryScreen._run(name, job, done, progress)`: a newer job with the
same name replaces the older one, and `done` runs on the screen. New lyrics asks the
site when it is first opened, and `new_lyrics.py` turns an update into words. The
windows are in `library_dialogs.py`. Writing lyrics, restoring and rmpc setup keep a
cancel-first confirmation, and 999 waits with closing while files are written.

The scanner recursively supports MP3, FLAC, and M4A. FLAC and M4A matching reads
native title, artist, album, and duration metadata and conservatively leaves
tracks with missing title or artist metadata unmatched.

Home (`tui/screens/home.py`) has a search field that opens its results in
Browse, and three cards: downloads, new lyrics and the library. It picks the
card that needs the user until they move. `services/lyrics_news.py` remembers
the last look for corrected lyrics and runs a new one when `check_lyrics` says
it is due. That check only reads; updating stays in Library, with its question
and backup.

Settings (`tui/screens/settings.py`) lists the common options in `GROUPS`.
A change is written at once by `config/edit.py`, which replaces only that
option's line in `config.toml`, keeps comments and other tables, and checks the
result before the atomic replace. Colours and icons apply at the next start.
Everything else, with paths, is under Advanced in `m` and is only shown.

External synchronized LRC files use the finalized audio path: `song.mp3`,
`song.flac`, and `song.m4a` map to `song.lrc` in the same directory. Content is generated before an atomic replace,
and read-only inspection or planning creates nothing. The legacy `lyrics_dir`
setting remains parseable but cannot redirect current output; neither historical
state nor rmpc configuration is an output-path authority. Existing centralized
files are not migrated by the application.

FLAC and M4A files are never converted. Mutagen writes standard plain-text
Vorbis `LYRICS` for FLAC and MP4 `©lyr` for M4A while preserving unrelated
metadata and the audio stream. Synchronized timing is kept in the adjacent LRC
because neither container provides an interoperable SYLT equivalent. Backups
and restore support MP3, FLAC, and M4A.

## Source of truth and Git workflow

The `main` branch is the active development source of truth. Keep milestones
inspectable, run the documented verification, and use reviewed pull requests
for production changes. Do not tag or publish a distribution as part of an
ordinary development milestone.
