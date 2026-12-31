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

### Home

`/` searches all songs, and the results open in Browse. The cards show your
downloads, songs whose lyrics were corrected on the site, and your library. `Tab`
chooses a card and `Enter` opens it. The songs you added last are below.

Once a day, 999 looks for corrected lyrics. It only looks: nothing changes until
you update them in Library. `r` looks again now.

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

A few titles belong to two or three different songs. 999 tells them apart as soon as
Library has recognised your file. The second one you download gets its era in the file
name, for example `Forever (DRFL).mp3`, so nothing is overwritten.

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

### Downloads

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

Reading, searching and checking your library never changes audio or lyrics. 999
asks first before it writes lyrics, puts back a backup or changes rmpc: `y`
confirms, `n` or `Esc` cancels, and `Enter` cancels unless you choose otherwise.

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
option by hand, remove the leading `#` and edit the value; your edits are never
overwritten. The common ones can be changed in the app: press `m`, then `s`. `Enter`
changes a setting and saves it at once, in the same file, and leaves the rest of
the file as it is. Colours and icons change the next time you open 999. `999 config init --print` shows the current defaults, and
`999 config init --force` resets the file (the old one is saved as
`config.toml.bak-<time>`).

| Option | Default | What it does |
| --- | --- | --- |
| `music_dir` | `~/Music/Juice WRLD/Unreleased` | Your music folder; downloads go here |
| `word_lyrics` | `"line"` | `"word"` keeps word-for-word timing |
| `icons` | `"nerd"` | `"plain"` shows icons that work without a Nerd Font |
| `colors` | `"terminal"` | Follow your terminal, or always `"dark"` or `"light"` |
| `start_downloads` | `true` | `false` lets added songs wait in Downloads |
| `ask_above_mb` | `500` | Ask before a bigger download; `0` never asks |
| `check_lyrics` | `"daily"` | How often to look for corrected lyrics: `"daily"`, `"weekly"` or `"never"` |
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

## Library

Library lists the MP3, FLAC and M4A files in your music folder. A row only says
something when there is something to know, such as "No lyrics" or "Without
timing". The panel on the right shows what the site and your file say about the
selected song, and what you can do when something is missing.

- `/` searches titles, albums, file names and the lyrics on your disk.
- `Tab` goes to the next list: all songs, **New lyrics**, songs without lyrics,
  songs without timing, songs that are not recognised, and files with a problem.
  Lists with nothing in them are left out.
- `y` opens the lyrics that are in your file or `.lrc`.
- `Enter` opens a menu with the lyrics, **Song info**, getting the lyrics of this song
  from the site, and choosing which song it is.
- `r` looks for songs you added, changed or removed yourself. It also tries to
  recognise songs that were not recognised before. Only sure matches are saved.
  Library does this by itself when it sees new or edited songs.
- `m` has the things that are needed now and then: finding lyrics for songs
  without them, songs you don't have, checking every file, backups, and lyrics in
  rmpc.

The site being offline never removes a saved match, and your list keeps working.

You can edit tags and rename or move songs in other programs. 999 remembers each
song by its sound, so it still knows which one it is. After cutting a song, it is
looked up again by its file name or title. That works while at least half of the
song is left. If it doesn't, choose the song yourself, see below.

### New lyrics

Opening this list compares your lyrics with the site. It shows which songs have
corrected lines, better timing, or lyrics that were missing before. The panel shows
your line and the line on the site. Nothing changes until you press `u`, which
updates every song in the list after asking once. Tick songs with `Space` to update
only those, or use the Enter menu for one song. Songs are backed up first.

Songs marked **Your version** are left out when you update all: you changed the
`.lrc` file, or the song is longer or shorter than on the site, for example because
you cut it. To replace your lyrics anyway, choose **Update only this song** in the
Enter menu, or tick the song. 999 notices changes to an `.lrc` file from the moment
it has once seen the same lyrics on the site. Older edits are only noticed when the
length is different too, by more than about 4 seconds.

Songs whose site lyrics are timed word for word are listed too, but only updated
when you choose them yourself. `m` shows which songs could not be compared and why.
`r` compares again.

### Search

Songs whose title, album or file name matches come first, then songs with the words
in their lyrics, with the matching line. Lyrics are searched from three letters. It
ignores case, spacing, apostrophes and ordinary punctuation, but does not guess
similar words. `Enter` or `↓` goes to the list, and `Esc` clears the search.

The first search reads your lyrics into a cache, and later ones only read files that
changed. Searching works offline and changes nothing.

### Songs you don't have

`m` → **Find songs you don't have** compares your library with the site's catalogue.
A song only counts as yours when it is recognised with certainty, so live versions,
remixes and demos stay separate songs, and files that are not recognised may appear
in the list. If a part of the catalogue could not be read, it says so. `/` searches
the list and `a` downloads the selected song.

### Choose which song a file is

When a song is not recognised, or recognised wrongly, select it and press `Enter`,
then `c`. Search for the right song and press `Enter` on it. This only saves which
song it is. It does not change your file.

999 keeps your choice when it refreshes or restarts, and when you edit tags or rename
the file. It belongs to the sound, so a cut or replaced file does not inherit it. Press `c` in the menu again to pick
another song.

### Which songs count as complete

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

Before 999 changes lyrics, it saves the old ones: the lyrics inside the file and the
`.lrc`. That takes a few kilobytes per song. The newest 30 backups are kept in:

```text
~/.local/share/999/backups/
```

**Library → `m` → Go back to a backup** lists them. `Enter` puts the lyrics of one
back. Tags you edited since then stay as they are. Songs you cut or moved since then
are left alone. The lyrics that are replaced are saved first, so you can undo it.

While 999 writes to a song it also keeps a full copy, and removes it when the new file
is checked. New downloads leave no backup, because you can download them again.

Older versions kept full copies of songs, which take much more space. 999 never
removes those by itself. They still work, and putting one back replaces the whole
file. In the same list, `x` deletes one backup, or all full copies at once.

This puts back the most recent backup:

```bash
999 restore
```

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
