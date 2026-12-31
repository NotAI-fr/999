# 999

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A Linux terminal app for finding, downloading and keeping a local Juice WRLD
library, with synced lyrics saved as `.lrc` files next to each song.

![The 999 home screen: search, a running download, corrected lyrics and the library](docs/assets/screenshots/home.png)

## Install

```bash
pipx install "git+https://github.com/NotAI-fr/999.git"
```

Then run `999`.

You need Linux, Python 3.11 or newer, `git` and
[`pipx`](https://pipx.pypa.io/). If the `999` command is not found afterwards,
run `pipx ensurepath` and open a new terminal.

### Update

Remove the old copy, then install again. Your music, settings, library data and
backups are kept.

```bash
pipx uninstall 999
pipx install "git+https://github.com/NotAI-fr/999.git"
```

If `999 --version` still shows `2.0.0b3` or older, that copy was installed
under the app's old name. Run `pipx uninstall juice-wrld-lyrics` as well, then
the two commands above.

## What it does

- **Queue and download many songs at once.** Search the
  [juicewrldapi.com](https://juicewrldapi.com/) catalogue, mark what you want
  and download it as a batch. Songs you already have are skipped.
- **Save synced lyrics as `.lrc`.** Lyrics are embedded in the song, and timed
  lyrics are also written beside it for your music player.
- **Keep lyrics up to date.** The site often corrects lyrics. 999 checks your
  whole library, shows what changed and updates the songs you choose.
- **Find a song from a line.** Search the lyrics in your own library offline, or
  search the whole catalogue by lyric.
- **Get session material.** Queue session edits and studio session files where
  the site has them.
- **See what you are missing.** Compare your library with the catalogue.

999 saves the old lyrics before it changes them, so you can go back.

## Screenshots

These are real captures of the app. The songs, lyrics and counts in them are
made up.

**Browse:** search by title, alternate title or lyric, listen to a song, and
download it while you keep browsing.

![Browse with a title search, ticks on songs that are in the library, a clock on one that is downloading, microphones on songs with a recording session, the details of the selected song and a song playing in the player bar](docs/assets/screenshots/browse.png)

**Downloads:** follow the running song, see what comes next, and try failed songs
again.

![Downloads with one song in progress, one that failed, one that comes next, one that waits and two that are done](docs/assets/screenshots/downloads.png)

**Library:** your songs, with search in titles and lyrics, and lists of the ones
that miss something.

![Library with the list of songs, tabs for new lyrics, songs without lyrics and songs without timing, and the details of the selected song](docs/assets/screenshots/library.png)

**New lyrics:** see exactly which lines the site corrected before updating. Songs you
cut, and `.lrc` files you edited, keep your version unless you pick them yourself.

![The New lyrics list in Library showing your line and the line on the site for one song](docs/assets/screenshots/lyric-updates.png)

## Using it

Press `1` to `4` to switch sections, `Enter` for what you can do with a song, `m`
for more, and `?` for the keys.

| I want to | Do this |
| --- | --- |
| Listen to a song before downloading it | Browse → select the song → `l` (needs `mpv`, see below) |
| Download songs | `2` Browse → `/` search → `a`, or tick several with `Space` first |
| See everything about a song | Select it in any list → `Enter` → Song info |
| Get a session edit or session files | Browse → select the song → `Enter` |
| Pick up songs I added or changed myself | `3` Library → `r` |
| Check for corrected lyrics | Library → `Tab` to New lyrics, then `u` updates them |
| Find a song from a line I remember | Library → `/` |
| Fix a wrong or unknown match | Library → select the song → `Enter` → Choose which song this is |
| See which songs I am missing | Library → `m` → Find songs you don't have |
| Restore a backup | Library → `m` → Go back to a backup |

Listening is optional and uses [mpv](https://mpv.io), a small media player from
your system's packages: `sudo pacman -S mpv`, `sudo apt install mpv` or
`sudo dnf install mpv`. Everything else works without it.

The icons beside songs need a [Nerd Font](https://www.nerdfonts.com) in your
terminal. If you see boxes instead, set `icons = "plain"` in
`~/.config/999/config.toml`.

The same work can be done from the command line:

```bash
999 search "Bandit"           # search the catalogue
999 status                    # check your library
999 lyrics-updates            # list corrected lyrics; changes nothing
999 lyrics-updates --apply    # back up, then write them
999 restore                   # undo from the latest library backup
```

The [user guide](docs/USER_GUIDE.md) covers everything else.

## Settings

Press `m`, then `s`, and change a setting with `Enter`. It is saved at once.

![The 999 settings: downloads, lyrics and look](docs/assets/screenshots/settings.png)

The one you are most likely to change is the music folder. It is where 999 looks
for songs and saves downloads, and it defaults to `~/Music/Juice WRLD/Unreleased`.
Once a day, 999 looks for corrected lyrics on the site and shows them on Home. It
changes nothing until you update them, and you can turn it off here.

Rare options are in `~/.config/999/config.toml`, each with an explanation.

## Supported formats

| Format | Lyrics inside the file | Synced lyrics |
| --- | --- | --- |
| MP3 | Plain and synced | In the file and in `.lrc` |
| FLAC | Plain | In `.lrc` |
| M4A | Plain | In `.lrc` |

Downloads are MP3-focused. Files are never converted. The `.lrc` has the same
name as the song, such as `song.flac` and `song.lrc`. 999 can also set up
[rmpc](https://github.com/mierak/rmpc) to show them, but rmpc is optional.

## Problems

Run `999 doctor` first. It checks the install, settings, library and connection
without changing anything.

To report a bug, open a [GitHub issue](https://github.com/NotAI-fr/999/issues)
with your `999 --version`, your Linux distribution, what you did and what
happened. `999 doctor --support-report` prints a report you can include. Read it
before you post it, and do not attach music, lyrics or passwords.

To remove 999, run `pipx uninstall 999`. Your music and 999's data folders stay
where they are.

## More

[User guide](docs/USER_GUIDE.md) ·
[Changelog](docs/CHANGELOG.md) ·
[Development](docs/DEVELOPMENT.md)

999 is an unofficial fan-made project. It is not affiliated with or endorsed by
Juice WRLD's estate, record labels, or the Juice WRLD API. This repository
contains no music or lyric collection. You are responsible for the media, lyrics
and services you access, and for complying with applicable law and service
terms.

Available under the [MIT License](LICENSE).
