# User Guide

## First run

Run:

```bash
999
```

This opens the terminal interface. It does not download anything or rewrite
rmpc configuration. If the default library is missing, Settings shows the
configured path and the next action without a traceback.

Press `?` in any section for its keys. The bottom line shows the most useful
ones. These work everywhere:

| Key | What it does |
| --- | --- |
| `1` to `4` | Home, Browse, Library, Downloads |
| `/` | Search |
| `Enter` | What you can do with the selected item |
| `m` | More: next or previous song, refresh, settings, help, quit |
| `p`, `←`, `→` | Pause the player, or skip 5 seconds |
| `Esc` | Close a window or leave a search field |

Letters type normally in a focused search field. `Enter` submits the search and
returns to the results.

Home shows library lyric coverage, the download queue, and catalogue counts from
the API's `/stats/` endpoint, cached like other catalogue data.

999 takes its colours from your terminal when it starts, so it follows your theme,
also a light or see-through one. After changing the theme, open 999 again.

### Browse

Browse searches titles by default, and the catalogue also matches alternate
titles: a song found by another name shows as `Title (aka Other name)`. Change
**Titles** to **Lyrics** to find a song from a line you remember. Categories and
eras can be chosen with or without a search. The list loads more songs by itself
as you move down. The icon beside a title says what you have: a tick is in your
music folder, a clock is waiting or downloading, and a crossed circle has no
audio on the site. The panel on the right says the same in words. The icons need
a [Nerd Font](https://www.nerdfonts.com) in your terminal. If you see boxes
instead, set `icons = "plain"` in `config.toml`.

A song and the site's separate entry for its recording session share one row, with
a microphone beside the title. The panel then also shows what the session entry
adds, such as the number of vocal takes. They are only joined when the names are
equal and it is clear which belong together; other sessions keep their own row. A
recording session does not always come with a session edit you can download.

- `l` listens to the selected song, and again pauses it.
- `a` downloads it straight away. You can keep browsing or add more songs, which
  download one after another. 999 only asks first above 500 MB.
- `y` opens the lyrics in their own window.
- `Space` ticks a song and moves to the next one. `a` then downloads every ticked
  song.
- `Enter` opens a menu with the rest: the lyrics, Song info, **Queue for later** (the song waits
  in Downloads until you press `a` on it or start the queue there), the session edit, the session
  files, cover art, and ticking the whole list.

The panel on the right shows what the site knows about the selected song: other
names, era, artists, producers, album, dates, studio, tempo, engineers, notes and
session files. **Song info** shows the same with the instrumental, the original
files and where your own file is.

Covers are fetched only when you ask and are cached. With the optional `Pillow`
package installed (`pipx inject 999 Pillow`, or the `covers` extra) the cover is
drawn in the terminal, otherwise `o` opens it in your image viewer.

### Player

The player stays at the bottom of every section while a song plays, and shows the
current line of the site's timed lyrics, so you can check them first. You can
also click its time line and keys. `m` has the next and previous song of the
list, downloading the playing song, and closing the player. `Esc` closes it too when no window or field is open. A song without main
audio plays its session edit. The song is streamed, so nothing is saved. This
needs `mpv` from your system's packages.

### Downloads and Library

Songs from Browse start by themselves. Downloads shows the running song at the top
with its progress. Below it are the songs that failed (**Needs you**), the ones
that come next, the ones that wait until you start them, and the last 50 that
finished.

- `d` downloads every waiting song. While songs are downloading it pauses instead:
  the running song is finished and the rest keep waiting.
- `a` downloads only the selected waiting song, or tries a failed one again.
- `x` takes a waiting or failed song off the list.
- `Enter` opens a menu for the song with **Song info**, which for a failed song also
  says what went wrong.
- `m` has "Clear waiting and failed songs" and "Clear the list of finished songs".

Taking songs off the list never deletes music or lyrics.

Library Sync, local refresh, verification,
and maintenance preview do not change audio or lyrics. Applying maintenance,
restoring, and changing rmpc setup remain cancel-first confirmations: `y`
confirms immediately, `n`/`Esc` cancels, and initial `Enter` cancels.

999 writes a default config on its first start. `999 config init` writes it
again on demand (`--print` shows it without writing; `--force` replaces an
existing config after backing it up).
`999 setup` remains a compatibility shortcut for an initial library lyric sync;
it does not configure rmpc. Only the explicit `999 rmpc setup` command changes
rmpc configuration.

## Configuration

The application configuration is `~/.config/999/config.toml`. 999 creates
it on first start, listing every option with its default value and a short
explanation, all commented out so the built-in defaults apply. To change an
option, remove the leading `#` and edit the value; your edits are never
overwritten. `999 config init --print` shows the current defaults, and
`999 config init --force` resets the file (the old one is saved as
`config.toml.bak-<time>`).

| Option | Default | What it does |
| --- | --- | --- |
| `music_dir` | `~/Music/Juice WRLD/Unreleased` | Your music folder; downloads go here |
| `word_lyrics` | `"line"` | `"word"` keeps word-for-word timing |
| `icons` | `"nerd"` | `"plain"` shows icons that work without a Nerd Font |
| `duration_tolerance` | `3.0` | Seconds of length difference still treated as the same recording |
| `api_base` | `https://juicewrldapi.com/juicewrld` | Catalogue API address |
| `timeout` | `20` | Seconds to wait for one API request |
| `delay` | `0.15` | Seconds between API requests |
| `cache_ttl_hours` | `24` | Hours to reuse cached catalogue answers |

Embedded
lyrics remain inside each audio file. External synchronized lyrics are written
beside the audio with the same basename:

```text
song.mp3
song.lrc
another-song.flac
another-song.lrc
third-song.m4a
third-song.lrc
```

The legacy `lyrics_dir` key remains readable so old configurations continue to
load, but it is deprecated and ignored for new LRC output. Existing centralized
files are not moved automatically. Local FLAC and M4A files are scanned and
synchronized natively without conversion. FLAC embeds plain-text Vorbis
`LYRICS`; M4A embeds standard MP4 `©lyr`; synchronized timing remains in the
adjacent `.lrc`.

## Manage your local library

The Library starts with four everyday actions: `/` searches song names, `f`
searches local lyrics, `r` refreshes the Library, and Enter opens the selected
song. Refresh checks for
new, changed, unchanged, and removed MP3, FLAC, and M4A files and safely updates
local catalogue knowledge. It does not rewrite music or silently replace a
manual match.

Song Details shows the selected track's catalogue match and lyrics. Use the
arrow keys and Enter to choose Change Match, Add or Replace Lyrics, or More /
Advanced. More holds occasional tools: Missing Library, verification, backups,
player integration and Maintain lyrics (whole-library lyric preview, then
confirm).

Sync keeps unchanged tracks fast and checks eligible unknown tracks against
the catalogue. Only confident identities are saved. A catalogue outage does
not erase trusted choices or make local Library functions unavailable.

### Search local lyrics

Press `f` in Library and type remembered words or a
phrase. Results update as you type. Use ↑/↓ to choose a track, Enter to return
to that track's Library details, or Escape to return without selecting.

Search covers embedded MP3, FLAC, and M4A lyrics plus adjacent plain or timed
`.lrc` text. It ignores case, repeated whitespace, apostrophe differences, and
ordinary punctuation, then performs a predictable substring match. It does not
guess similar wording. One row is shown per track even when a chorus matches
several times. If embedded text duplicates an adjacent LRC line, the LRC form
is shown so its real timestamp is retained.

The first search lazily refreshes a rebuildable cache. Later openings reuse
unchanged tracks; changed audio or LRC files are re-read individually and
removed tracks disappear. Typing never rescans media. Search makes no catalogue
or API request and does not run Sync or modify audio, lyrics, state, backups,
downloads, or rmpc configuration.

Missing Library loads cached/paginated catalogue data in the background. It
uses stable catalogue IDs only: duplicate titles and live, remix, session,
demo, extended, or numbered versions remain separate. Local Unknown tracks are
shown as a separate count and never used as loose-title proof of ownership. If
pages cannot be loaded, coverage is labelled partial or unavailable. `/`
filters loaded results and `a` adds the selected recording to the normal
Downloads queue without starting it.

To resolve an Unknown track—or correct a wrong automatic match—select it and
press `c`. The **Match manually** chooser searches using the local title; press
`/` to refine the search, use the arrow keys to choose a clearly identified
candidate, and press Enter to save it. This saves only catalogue identity state
and marks the choice as manual and locked. It does not modify the audio,
lyrics, sidecar, backups, downloads, or rmpc configuration.

A valid manual lock survives normal Sync, automatic backfill and restart. It is
tied to the current audio content, so a changed or replaced file does not
inherit it. To pick a different recording, press `c` again.

Select a song and press `l` to refresh lyrics for only that song. The CLI
`999 sync` command is the separate scriptable lyric-maintenance workflow; it
may modify lyrics and should not be confused with the TUI's state-only Sync
Library action.

**Fully covered** describes local lyric health, not catalogue identity. A FLAC
or M4A file is fully covered when it has embedded plain lyrics and its adjacent
`.lrc` contains timestamped lyric lines. MP3 keeps its existing synchronized
embedded-lyrics requirement. A locally covered track may still show **Catalogue match:
Unknown**; that only means automatic refresh cannot identify a safe catalogue
record yet; it does not mean the existing lyrics are broken.

## Check health

```bash
999 status
```

Use this when you simply want to know whether the library is up to date.

`999 scan` is the advanced catalogue-matching diagnostic. Its **Catalogue
uncertain** count means identity could not be established safely; it does not by
itself mean that local lyrics are missing or broken.

## Clean clearly stale state records

Preview first:

```bash
999 state clean
```

If the listed records are genuinely obsolete, apply the cleanup:

```bash
999 state clean --yes
```

The apply command writes a timestamped `state.json.pre-clean-...bak` safety
copy before an atomic state update. It removes no audio or LRC files. Ordinary
missing relative entries are retained because they may describe music moved
within the configured library.

## Find songs in the API catalogue

```bash
999 search "rental"
999 search --lyrics "a line you remember"
999 info "Rental"
```

Search and info provide catalogue metadata and discovery.

## Acquisition

The acquisition workflow is explicit: a resource must first be selected before it can be added to an acquisition job.

The workflow commands:

```bash
# Search for downloadable candidates
999 acquire search "rental"

# Add one or more items (1-based index, e.g. 1 or 1,2,4)
999 acquire add "rental" --index 1

# Add from a plain-text manifest file
999 acquire manifest manifest.txt

# List queued acquisition jobs
999 acquire jobs

# Run an acquisition job
999 acquire run <job-id>

# Retry failed or pending items in a job
999 acquire retry <job-id>

# Delete a job record
999 acquire delete <job-id>
```

The acquisition system maintains persistent job state, skips already-present files, supports HTTP range download resumption, validates payloads, and automatically applies the lyrics and rmpc pipeline to downloaded MP3s.

## rmpc lyrics behavior

Songs with API synchronized lyrics get:

* embedded ID3 SYLT
* a same-basename `.lrc` beside the audio for rmpc

Songs with only ordinary API lyrics get:

* embedded ID3 USLT

Those plain-only songs are still tagged correctly, but rmpc's synchronized Lyrics pane does not display them without timestamps.

## Troubleshooting

```bash
999 doctor
```

Doctor reports clear `PASS`, `WARN`, and `FAIL` results for the installed
command/Python package, configuration, state and cache JSON, the configured
music directory and supported-format counts, one small catalogue connectivity
probe, backup storage, and optional rmpc integration. It does not hash the
library, run Sync, write cache/state, invoke downloads, or change rmpc.

For support, print or deliberately save a JSON report:

```bash
999 doctor --support-report
999 doctor --save-report ./999-support.json
```

The report is sanitized by default: it contains no song list or state content,
and home paths and common credential forms are redacted. Review any report
before sharing it, as unusual third-party error text cannot be guaranteed to
follow common formats.

## Shell completion

`999` generates completion directly from its current command definitions, so
the suggestions cover the installed commands, nested actions, and options.
Generation is read-only and does not load application configuration, state, or
catalogue data.

Bash (requires the normal `bash-completion` setup):

```bash
mkdir -p ~/.local/share/bash-completion/completions
999 completion bash > ~/.local/share/bash-completion/completions/999
```

Zsh:

```zsh
mkdir -p ~/.zfunc
999 completion zsh > ~/.zfunc/_999
```

Ensure `fpath=(~/.zfunc $fpath)` appears before `autoload -Uz compinit &&
compinit` in `~/.zshrc`.

Fish:

```fish
mkdir -p ~/.config/fish/completions
999 completion fish > ~/.config/fish/completions/999.fish
```

Open a new shell after installation, and regenerate the file after updating
`999`. Each generated script also binds the old `juice-lyrics` command name.

For detailed matching:

```bash
999 scan
```

For metadata verification:

```bash
999 verify
```

For advanced or scripted rmpc checks:

```bash
999 rmpc verify
```

## Backups

MP3, FLAC, and M4A metadata changes create timestamped backups under:

```text
~/.local/share/999/backups/
```

The newest 10 library backups are kept. Copies made while downloading new songs
are kept separately (also the newest 10), so downloads never push out library
backups.

Backups can be browsed and restored from **Library → Backups**. For scripted or
unusual recovery, restore the most recent library backup with:

```bash
999 restore
```

Restoring puts back the audio and any `.lrc` files saved with it.

## Paths

Default local library:

```text
~/Music/Juice WRLD/Unreleased
```

External synchronized lyrics:

```text
song.mp3
song.lrc
another-song.flac
another-song.lrc
third-song.m4a
third-song.lrc
```

The audio path is authoritative; no global LRC destination is configured.
Existing centralized LRC files are not moved automatically. Use the separate
explicit migration utility if migration is required.

## Installing an older version

The [README](../README.md#install) installs the newest code. To go back to a
published version, remove the current copy and add the version's tag:

```bash
pipx uninstall 999
pipx install "git+https://github.com/NotAI-fr/999.git@v2.0.0b5"
```

`v2.0.0b3` and older were named `juice-wrld-lyrics`, so remove them with
`pipx uninstall juice-wrld-lyrics` before installing a newer version again.

## Data folders and older installs

999 keeps its data in the standard XDG folders:

```text
~/.config/999/
~/.cache/999/
~/.local/share/999/
```

Before it was called 999, the project was named juice-wrld-lyrics and kept its
data under `juice-lyrics` folders. On first start, 999 renames each existing
`juice-lyrics` folder to `999` in place (nothing is copied or deleted) and
leaves a `juice-lyrics` link pointing at the new folder. If a folder cannot be
renamed, 999 keeps using it where it is. The old `juice-lyrics` command still
works and runs the same program as `999`.
