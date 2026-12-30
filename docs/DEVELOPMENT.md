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

In Downloads, press `A` to download the eligible waiting queue sequentially.
Use arrows or `j`/`k` to select an individual queued song,
Home/End for the first or last song, and PageUp/PageDown for longer queues.
Enter opens track details and Escape returns to the queue. Press `r` to refresh.
Completed backend records are counted but hidden from the active queue; failed
songs remain visible. Press `d` to start the explicitly selected queued song;
the whole-queue `A` action remains cancel-first. The runner uses the existing
download, validation, lyric, LRC, state, backup, and rmpc pipeline. Press `t`
on a failed song to retry it immediately. A verified
finalized file may reuse the existing media safely; otherwise the downloader
resume/redownload path is used. Active-download cancellation remains unavailable.
Use `x` to remove a waiting/failed song, `c` to clear waiting and failed songs,
and `H` to clear completed history. These record-only actions never delete
downloaded music or lyrics; active downloads cannot be cancelled yet.
Failed and active entries are skipped and remain available for their explicit
actions. The one-line footer advertises only the primary action and context;
`?` keeps Remove, Clear, history cleanup, Refresh, and Retry discoverable
without making the normal workflow look like queue administration.

In Library, arrows or `j`/`k` select local MP3, FLAC, and M4A tracks, Home/End select the first
or last track, and PageUp/PageDown move through longer lists. Press `/` for a
local title/filename search and use the Status selector for Matched, Unmatched,
Synced lyrics, Plain lyrics, No lyrics, or Needs attention. These filters operate
on the loaded snapshot and do not contact the catalogue API or rescan files.
Press Enter for track details in narrow terminals, Escape to return, and `r` to
refresh the read-only snapshot. The
scanner recursively supports MP3, FLAC, and M4A. FLAC and M4A matching reads
native title, artist, album, and duration metadata and conservatively leaves
tracks with missing title or artist metadata unmatched.

In Settings, the Music folder, Download folder, sidecar lyric behavior, and rmpc status are
shown before the Advanced configuration, provenance, cache, and state details.
Arrows or `j`/`k` inspect values; Home/End and PageUp/PageDown navigate longer content.
The view reports the active config file, reliable default/config/runtime source
labels, that external lyrics live beside each song, path existence, and whether
rmpc indexes the music tree containing those sidecars. Press `r`
to refresh. The screen is strictly read-only: configuration changes and setup
remain CLI-only, and no missing XDG paths are created.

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
