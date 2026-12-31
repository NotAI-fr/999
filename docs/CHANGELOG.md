# Changelog

This project follows [Semantic Versioning](https://semver.org/) and uses PEP
440-compatible Python versions. Dates are added only when a release is
published.

## [Unreleased]

### Added

- `Enter` on a song in Browse opens a menu with everything you can do with it,
  including **Song info**: other names, era, length, artists, producers, lyrics,
  session files and where your own file is.
- **Song info** in the `Enter` menu of Downloads and Library too.
- Icons beside the title in Browse: a tick for songs already in your music
  folder, a clock for songs in Downloads, and a sign when the site has no audio.
  They need a Nerd Font; `icons = "plain"` in `config.toml` works with any font.
- 999 remembers songs by their sound, so they stay recognised after you edit tags,
  rename or move them. Library looks up new and edited songs by itself.
- Your own lyrics are kept: a song you cut or an `.lrc` file you edited is marked
  **Your version** in New lyrics and left out when you update all.
- Settings can be changed in the app and are saved at once. New options: `colors`,
  `start_downloads`, `ask_above_mb` and `check_lyrics`.
- 999 looks once a day for corrected lyrics and shows them on Home. It only looks;
  `check_lyrics` changes how often, or turns it off.
- `m` opens a menu with the things that are needed now and then.
- "Queue for later" in the Enter menu of Browse adds songs without starting them.
- `Esc` closes the player when no window or field is open.

### Changed

- Backups only hold the old lyrics now, a few kilobytes per song, instead of copies of
  whole songs. Going back changes only the lyrics and can be undone. Downloads leave no
  backup. Full copies from older versions stay until you delete them with `x` in
  **Go back to a backup**, which also shows how much space they take.
- New look: softly tinted blocks instead of boxes and lines, and one line of keys at
  the bottom. The colours are made from your terminal's own background, text, blue,
  green and red, in dark and light themes.
- `a` in Browse downloads at once and you can keep browsing. Songs that were
  already waiting in Downloads keep waiting. 999 asks first above 500 MB.
- Browse is one long list that loads more songs by itself, with the search and
  the filters on one line.
- A song and its recording session are one row in Browse, with a microphone beside
  the title, instead of two rows of which one had no audio.
- The panel in Browse shows song info: recording dates, studio, release or leak date,
  tempo, engineers and notes from the site. `y` opens the lyrics in their own window.
- Fewer keys. In Browse, `n`, `p`, `M`, `u`, `c`, `s` and `S` moved into the Enter
  menu or are no longer needed. The player uses `p` to pause and `←` `→` to skip;
  `P`, `[`, `]`, `<`, `>`, `+` and `X` are gone and their actions are in `m`. In
  Library, player integration moved from `p` to the More menu (`x`).
- Short messages, such as "Downloaded 3 songs", appear in the top line instead of a
  pop-up in the corner.
- Home starts with search, then shows your downloads, corrected lyrics and library,
  and the songs you added last. The catalogue counts are gone.
- `Esc` closes windows a little sooner.
- Moving through a large Library is as quick as through a small one. Lists only
  draw the songs on screen.
- Downloads is redrawn: the running song with its progress at the top, then songs
  that need you, come next, wait, or are done. Finished songs stay visible with
  the time, and problems are said in plain words.
- Fewer keys in Downloads. `d` downloads everything that waits, or pauses. `a`
  downloads or retries the selected song. `A`, `s`, `t`, `c` and `H` are gone;
  clearing the lists is in `m`.
- Library is redrawn. Its lists are tabs: all songs, New lyrics, and the songs that
  miss lyrics, timing or a match. A row only says something when something is missing.
- Corrected lyrics are a list in Library instead of a window over it, with your line
  and the site's line. `u` updates all of them, or the ticked ones, after asking once.
- One search in Library for titles and lyrics, with results as you type.
- Fewer keys in Library. `f`, `x`, `n`, `g`, `v`, `b`, `l` and `c` are gone; their
  actions are in the Enter menu or `m`. `y` opens the lyrics of your file.

### Fixed

- Different songs with the same title, such as the ones called Forever, are told apart by
  the site's song ID. Having one no longer marks the others as yours or blocks their
  download. When the file name is taken, the era is added: `Forever (DRFL).mp3`.
- A song you delete, move or add while 999 is open no longer keeps its old place: the
  ticks in Browse, Library and Home follow when you come back to 999 or change section.
- Copies in hidden folders inside the music folder, such as Syncthing's `.stversions` or a
  trash folder, no longer count as songs you have.

## [2.0.0b5] - 2026-12-30

### Added

- Listen to a song before acquiring it: `l` in Browse streams it in a small
  player that stays at the bottom of every section. `P` pauses, `[` and `]`
  skip 5 seconds, `X` closes it, and the time line can be clicked. Nothing is
  saved. This needs `mpv`; without it the rest of 999 works as before.
- The player shows the current line of the site's timed lyrics, so you can check
  the sync first. `<` and `>` play the previous or next result, and `+` adds the
  playing song to Downloads. A song without main audio plays its session edit.
- Known limit: the player was tested with the real site, but not yet by anyone
  with the sound on.

### Fixed

- The Category and Era filters in Browse no longer keep saying "Loading…" after
  they have loaded.
- The Dashboard shows the current download count when you come back to it,
  without pressing `r`.
- A song no longer stays stuck as "downloading" when 999 was killed just before
  its download started. It goes back in the queue the next time 999 opens,
  unless another 999 is still downloading.

### Changed

- The README has one install command, which installs `main`, and new
  screenshots.

## [2.0.0b4] - 2026-12-22

Before installing this version, run `pipx uninstall juice-wrld-lyrics` once.

### Fixed

- Retrying a download whose lyrics request failed now fetches the lyrics
  instead of finishing without them.
- Downloads no longer push out library backups. Each kind keeps its newest 10,
  and `999 restore` picks the latest library backup by default.
- Restoring a backup also restores the `.lrc` files in it.
- Owning a song no longer blocks its remix, demo or other bracketed version.
- Quitting during a batch waits only for the current song. `s` stops the queue
  after the current song.
- Changing the queue during a batch no longer mixes up songs, and `d`/`t`
  cannot start a second download alongside it.
- A damaged state file is kept as a copy instead of being overwritten, and
  Doctor reports it.
- Lyric Updates stays open while it is writing.
- A connection that drops mid-answer is retried.

### Changed

- Start-up no longer re-reads every unchanged song in the library.
- `.lrc` files are written even when rmpc is not installed; `--no-rmpc` turns
  them off.
- `sync`, `setup` and `embed` share one engine.
- Removed unused dialogs and helpers.

### Lyric Updates and settings

- Added Lyric Updates (Library → `n`, or `999 lyrics-updates`), which finds
  corrected or new lyrics for the whole library and backs up before writing.
- Word-for-word lyrics are reduced to line timing unless `word_lyrics = "word"`.
- `config.toml` is created on first start with every option explained.

### Naming

- Removed the remaining juice-wrld-lyrics naming. The pipx/pip distribution is
  now `999` (`pipx uninstall juice-wrld-lyrics` once, then install again), and
  data lives in `~/.config/999`, `~/.cache/999` and `~/.local/share/999`.
  Existing `juice-lyrics` folders are renamed in place on first start, with a
  `juice-lyrics` link left behind; nothing is copied or deleted. The
  `juice-lyrics` command keeps working as an alias.

### Acquisition

- Added session edits (all takes combined) and studio session files
  (ProTools / Logic / multi-track stem zips). The site keeps these in its
  `Session Edits/` and `Studio Sessions/` folders rather than on song records,
  so 999 now indexes those folders and pairs files with songs by title,
  version and era. In Browse, Enter shows what a song has; `s` queues the
  session edit and `S` queues the session files, including for recording
  session entries whose own audio is unavailable. CLI:
  `999 acquire sessions QUERY [--index N] [--files | --all]`.
- Session edits get embedded lyrics and an `.lrc` sidecar like normal songs.
  Files are saved in the normal download folder.
- Session edits and songs no longer count as duplicates of each other, and a
  file size reported by the site lifts the 1 GB download cap for that file.

### Browse and Dashboard

- Browse shows which alternate title a search matched (`Title (aka Other)`)
  and lists alternate titles in song details and `999 info`.
- New **Search in → Lyrics** mode and `999 search --lyrics` use the API's
  lyric-text search and show the matching line.
- `c` in Browse shows cover art on request. Images are cached; terminal preview
  uses Pillow when installed (optional `covers` extra), otherwise `o` opens the
  image viewer. No new required dependency.
- Redesigned Dashboard: header with quick actions, lyric-coverage meter, and a
  Catalogue panel with counts from `/stats/`.

### Library

- Slimmed the Library down to what is used day to day: browsing, lyric
  search, Change Match, Missing Library and More → Maintain lyrics.
  Removed guided Maintenance, Library Issues, Duplicates, Metadata Repair,
  catalogue identity rebuild
  (`999 state rebuild-identities`) and the manual-lock Unlock action.
  Existing manual matches are still honoured.

### Downloads

- A dropped connection no longer saves a cut-off song as complete; the
  download resumes from the partial file instead.
- Adding, removing or clearing queue items while a download runs no longer
  loses or reverts those changes.
- Queue progress is written at most once a second instead of every 128 KB.
- The already-downloaded check only counts audio files, recognises the same
  file in a sub-folder, and scans the library once per batch.

### API

- Catalogue requests retry briefly on rate limits, server errors and
  timeouts, and fall back to expired cached results when offline.

## [2.0.0b3] - 2026-09-30

This beta makes routine local-library care easier to follow while keeping
catalogue choices and file changes explicit.

### Library and maintenance

- Added guided Maintenance that refreshes incrementally, summarizes library
  health, then walks through required decisions one song at a time.
- Simplified matching: existing matches are reused, uncertain recordings stay
  a human choice, and saved manual choices are preserved.
- Connected matching directly to lyric availability. After a match, Maintenance
  checks for lyrics and opens the existing preview and confirmation before a
  write. Missing lyrics can also be handled directly from Song Details.
- Added arrow-key and Enter actions in Song Details and More / Advanced, with
  clearer catalogue, lyric, and metadata status.
- Added skip, stop, and resume-by-rechecking behavior plus a completion summary;
  optional improvements do not block required work.
- Kept catalogue outages understandable and bounded. Existing trusted matches
  remain safe while online matching is skipped.

### Lyrics and reliability

- Included offline Local Lyrics Search from `v2.0.0b2`, covering embedded
  MP3/FLAC/M4A lyrics and adjacent plain or timed LRC files, with timestamps for
  timed matches and an incremental local index.
- Reused unchanged library and lyrics-index data across refreshes and searches;
  follow-up actions primarily refresh the affected song.
- Expanded isolated acceptance coverage with generated MP3, FLAC, and M4A
  fixtures, timed LRC, guided matching, protected lyric writes, skip/resume,
  and repeat-Maintenance checks.

### Installation

- Made the GitHub release and immutable tag the recommended installation path.
  `v2.0.0b2` and `v2.0.0b1` remain available as fallback releases; `main` is
  the moving development version.

## [2.0.0b2] - 2026-09-28

This beta promotes the offline Lyrics Search experiment into the main product.

### Library and lyrics

- Added local phrase search across embedded MP3, FLAC, and M4A lyrics and
  adjacent plain or timed LRC files. Timed LRC matches retain their timestamps.
- Added a rebuildable incremental lyrics index so unchanged tracks are reused,
  changed audio or sidecars are refreshed individually, and removed tracks
  disappear from results.
- Kept Lyrics Search offline and read-only for media, lyrics, state, backups,
  downloads, and player configuration.

### Documentation and installation

- Promoted `2.0.0b2` as the recommended beta with direct tag-based pipx install
  and troubleshooting guidance.
- Kept `v2.0.0b1` available as the previous immutable fallback.

## [2.0.0b1] - 2026-09-25

This is the first beta release of the redesigned `999` product.

### User experience

- Made `999` the primary command while retaining `juice-lyrics` as a legacy
  alias and preserving the existing `juice-lyrics` XDG data namespace.
- Added the keyboard-first Textual interface for Dashboard, Browse, Library,
  Downloads, and Settings, with global Help and consistent confirmations.
- Made **Sync Library** the routine one-button Library workflow and added
  focused Issues, Duplicates, Missing Library, backup/restore, manual match,
  and metadata-repair views.

### Library and lyrics

- Added native recursive MP3, FLAC, and M4A discovery and format-aware
  metadata, lyric, status, backup, restore, and verification behavior.
- Standardized synchronized external lyrics as atomic adjacent
  same-basename `.lrc` files. No audio conversion or centralized lyric output
  occurs.
- Added conservative catalogue backfill, manual identity locks, explicit
  identity rebuild, stale-state cleanup, and regression coverage for Bandit
  (`94107`) and 10 Feet (`94102`).
- Added transactional metadata repair for selected fields with backup,
  preservation checks, state-conflict protection, rollback, and post-edit
  manual-lock rebinding.

### Downloads and integration

- Added explicit catalogue browsing, a durable download queue, safe resume,
  response/size/checksum validation, retry, and post-processing.
- Kept queue addition separate from confirmed download execution.
- Added optional rmpc verification/setup and sidecar notification without
  rewriting rmpc configuration during normal startup or Library Sync.

### Operations and distribution

- Added bounded read-only `999 doctor` diagnostics with an optional sanitized
  support report.
- Added generated Bash, Zsh, and Fish completion from the actual CLI tree.
- Added deterministic wheel/sdist contents and clean-install acceptance for
  both console scripts without depending on the source checkout.
- Added incremental snapshot reuse and state-safety checks to avoid redundant
  hashing, metadata reads, API searches, and state writes.

### Compatibility and limitations

- Existing configuration, state, cache, backups, queue, and history remain in
  the `juice-lyrics` XDG namespace; no automatic migration is required.
- Acquisition/post-processing remains MP3-focused. FLAC and M4A support is for
  existing local-library files.
- Active download cancellation is not included in this beta candidate.

## [1.4.0] - 2026-08-25

### Backend and acquisition baseline

- Resolved live Juice WRLD API path resources into authorized download URLs
  with correct encoding and filename extraction.
- Preserved HTTPS-by-default transport with explicit HTTP fallback.
- Added safe catalogue search/info commands, multi-index and manifest queueing,
  persistent acquisition jobs, sequential execution, retry, and deletion.
- Added `.part` downloads, resume, size/checksum validation, maximum-size
  protection, destination checks, and atomic finalization.
- Added MP3 lyric post-processing with ID3 SYLT/USLT and rmpc-compatible LRC
  generation.
- Established the initial API, scanner, matching, lyrics, rmpc, backup,
  configuration, state, and acquisition service boundaries.

[2.0.0b2]: https://github.com/NotAI-fr/999/releases/tag/v2.0.0b2
[2.0.0b1]: https://github.com/NotAI-fr/999/releases/tag/v2.0.0b1
[2.0.0b5]: https://github.com/NotAI-fr/999/releases/tag/v2.0.0b5
[2.0.0b4]: https://github.com/NotAI-fr/999/releases/tag/v2.0.0b4
[2.0.0b3]: https://github.com/NotAI-fr/999/releases/tag/v2.0.0b3
[1.4.0]: https://github.com/NotAI-fr/999/releases/tag/v1.4.0-backend-complete
