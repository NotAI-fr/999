# Architecture

## Design goal

Keep the application lightweight and easy to use while preventing the CLI from becoming a giant module that owns every responsibility.

The user-facing CLI should be a thin layer over reusable services.

## Desired dependency direction

```text
CLI / TUI
   |
   +--> API
   +--> Library
   +--> Lyrics
   +--> rmpc
   +--> Acquisition
   +--> Backup
   +--> Config
```

Reusable modules should not import application commands from `cli.py` merely to reuse helper functions.

## API layer

Responsibilities:

* HTTP requests
* API base URL handling
* timeouts
* retry behavior
* search
* song lookup
* pagination
* response normalization
* caching

The API layer should not know about terminal prompts, MP3 tagging, or rmpc UI.

## Library layer

The Library TUI is an orchestration frontend over the same scanner, status,
sync, verification, backup/restore, and rmpc services used by the CLI. It never
shells out to `999` and does not duplicate matching or media mutation rules.
Planning and verification are read-only; applying a reviewed plan, restoring a
backup, and configuring rmpc require explicit cancel-first confirmation.

Responsibilities:

* scan local MP3, FLAC, and M4A files recursively
* extract metadata
* duration handling
* fingerprints/state
* duplicate detection
* matching local files to API records
* incremental sync decisions

Matching must remain version-aware, alias-aware, and duration-aware.

Local lyric health and catalogue matchability are independent axes. Coverage
uses format-aware embedded lyric verification plus an adjacent LRC that parses
to at least one timestamped lyric line. A catalogue match is required to fetch
or refresh lyrics, but is not required to recognize an already covered local
track. Ordinary TUI maintenance protects fully covered unmatched tracks; an
explicit per-track refresh may retry conservative matching without changing the
file when no safe candidate is found.

One-button Library Sync uses `services/library_index_sync.py` as the shared
incremental orchestration boundary. It compares cheap filesystem fingerprints
to classify unchanged, new, changed, and removed current-library paths; reuses
safe snapshot/identity information for unchanged files; invalidates identity
trust when file evidence changes; and offers new, changed, and Unknown MP3,
FLAC, and M4A tracks to the normal conservative matcher. Confident identities
are atomically merged without inferring lyric-processing state. Removed paths
are retired rather than destructively deleting historical/custom state.

The TUI runs Sync in a worker and prevents concurrent duplicate runs. Ordinary
Sync does not mutate audio, lyrics, backups, downloads, or rmpc configuration.
The older Refresh action remains a direct read-only local rescan.

## Lyrics layer

Responsibilities:

* parse API LRC-style `synced_lyrics`
* produce MP3 SYLT frames
* produce MP3 USLT frames
* write standard plain-text FLAC/Vorbis `LYRICS` comments
* write standard plain-text M4A/MP4 `©lyr` atoms
* verify lyric frames
* write `.lrc` text when synchronized lyrics exist

It must never manufacture timestamps for plain lyrics.

## rmpc layer

Responsibilities:

* generate same-basename `.lrc` sidecars beside audio for synced lyrics
* locate/configure the user's rmpc config safely
* preserve unrelated rmpc settings/layout/keybinds
* trigger lyric re-indexing where supported
* provide diagnostics

The finalized audio path is authoritative for external lyrics. Historical state,
rmpc configuration, and the deprecated `lyrics_dir` setting cannot redirect a
new write. A generated sidecar is passed to rmpc's individual-path indexing
boundary.

## Backup layer

Responsibilities:

* timestamped backups of the old lyrics (`backup/lyrics.py`): `Song.mp3.lyrics.json`
  with the lyrics inside the file, and the old `.lrc`
* manifests
* restore: lyrics only, after a check that the sound is still the same; the lyrics
  it replaces are backed up first
* rollback after verification failures, from a full copy that is removed once the
  new file is verified
* full copies from older versions stay restorable and are only deleted on request

## Configuration layer

Responsibilities:

* XDG config paths
* persistent settings
* validation
* default values

Do not hard-code a particular user's home directory.

## State layer

Track enough information to skip unchanged files safely.

State should include a local file identity/fingerprint and enough processing information to know whether lyrics/rmpc output are current.

Losing state must be recoverable: the application should be able to rescan and reconstruct it.

Exact library-relative keys are authoritative. An older basename-only key may
be read when both the local file and historical record are unambiguous; it is
not automatically duplicated or deleted. Clearly stale nonexistent absolute
external references are ignored by normal lookup and may be pruned only through
the preview-first state cleanup service, which makes a safety copy and writes
atomically.

## Acquisition layer

Responsibilities:

* resource models
* explicit resource selection
* acquisition items
* transport/download
* manifests
* persistent job state
* progress
* temporary files
* validation
* retry/resume
* duplicate handling
* post-download coordination

Acquisition should not directly perform lyric embedding or rmpc configuration. It should hand successfully acquired local files to the existing library/post-processing workflow.

### Acquisition flow

```text
resource/API result
       ↓
explicit selection
       ↓
resource resolver
       ↓
AcquisitionItem
       ↓
persistent job
       ↓
job runner
       ↓
downloader
       ↓
validation/finalization
       ↓
post-processing
       ↓
library / lyrics / rmpc
```

### Downloader

`downloader.py` is responsible for transport only.

Its responsibilities include:

* HTTPS transport
* streaming
* timeout handling
* ordinary HTTP error handling
* retry handling
* temporary `.part` files
* resumable transfers where supported
* size validation
* checksum validation
* progress reporting
* atomic finalization
* failure cleanup

It must not perform:

* catalogue searching
* resource discovery
* local/API matching
* lyrics embedding
* rmpc configuration

### Persistent jobs

`jobs.py` provides persistent acquisition state.

Jobs are JSON-backed under the XDG data directory and are written atomically.

Job state includes the selected `AcquisitionItem` and per-item state/progress/error information.

Interrupted transient states can be recovered without losing successful completed items.

### Duplicate detection

Duplicate detection prefers:

1. SHA-256 identity when available
2. consistent destination
3. normalized title/version matching

Interrupted `.part` files are not treated as completed resources.

Different explicit versions, such as v1 and v2, must not automatically be considered duplicates.

## Playback layer

`playback/base.py` describes an audio player (play a URL, pause, seek, stop,
status). `playback/mpv.py` implements it with one hidden `mpv` process, which
is optional and started by the first song. mpv holds one end of a private
socket pair and quits when that closes, so nothing keeps playing after 999 is
killed. The user's own mpv configuration is ignored and never changed.

`services/preview.py` holds the rules for listening to a catalogue song before
acquiring it, including the previous and next song. Neither may import Textual: other front ends reuse them.
Status arrives on a background thread, so a front end hands it over to its own
thread. Previews only stream. They never touch the library, the download queue
or the disk.

`lyrics/timeline.py` finds the line being sung, from the same lines that 999
would save as `.lrc`. `services/queue_additions.py` adds a song to Downloads,
including the fallback to its session edit, for Browse and the player alike.

The app owns one `PreviewPlayer`. Every section has a `tui/player_bar.py` bar
that only draws its current state.

`services/download_runner.py` runs the downloads, on its own thread and without
importing Textual. It runs one download at a time, whichever screen asked for
it, and stops between songs. `add` starts songs that were just queued, or puts
them after the running ones. The app owns one `DownloadRunner` and passes its
news to the Downloads screen and the tabs.

`services/owned_songs.py` tells which catalogue songs are already in the music
folder, by the same rules that make Downloads skip them.

Shared parts of the screens: `tui/row_list.py` draws only the visible rows of a
list, `tui/dialogs.py` has the confirmation, menu and song info windows,
`tui/screens/base.py` the frame with tabs, player and key line, `tui/palette.py`
the colours, `tui/icons.py` the signs and `tui/app.tcss` the stylesheet.

## CLI layer

Responsibilities:

* parse arguments
* choose commands
* call services
* render friendly output
* collect explicit user confirmation where needed

Normal user commands should be easy to remember.

The product and primary executable are named `999`. The legacy
`juice-lyrics` console script resolves to the same `juice_lyrics.cli:main`
function. The import namespace remains `juice_lyrics`. Persisted XDG paths are
under `999`; `config.settings.storage_dir` adopts a legacy `juice-lyrics`
folder by renaming it in place, so there is never a second storage tree.

## UI layer

Long term, an interactive TUI can sit on top of the same services.

The TUI must not contain business logic itself.

Both CLI and TUI should reuse the same API, acquisition, library, and lyrics services.

## Important existing behaviors to preserve

* explicit version matching
* known aliases
* duration matching
* SYLT first / USLT fallback
* rmpc `.lrc` generation only for synced lyrics
* backups before MP3, FLAC, or M4A metadata changes
* verification after writes
* incremental sync

## Acquisition → library integration

Acquisition owns transport and persistent job state.

After a successfully acquired MP3 is written, the optional post-processing hook passes the file through the existing lyrics engine.

For MP3, synced lyrics become ID3 SYLT and a same-basename `.lrc` beside the audio.

MP3 plain lyrics become ID3 USLT. FLAC embeds standard plain-text Vorbis
`LYRICS`; synchronized timing remains in the adjacent `.lrc` because Vorbis
comments have no interoperable equivalent to ID3 SYLT. M4A embeds standard
plain-text MP4 `©lyr`; its synchronized timing likewise remains in the adjacent
`.lrc`. No audio format is converted.

Acquisition post-processing remains MP3-only. Native FLAC and M4A support
applies to existing local-library files.

Post-processing errors fail the individual job item and are persisted.
