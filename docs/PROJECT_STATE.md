# 999 project state

What is true of the app today. If the code and this file disagree, the code is
right. Older milestones are in `CHANGELOG.md` and the Git history.

## At a glance

- Repository: `NotAI-fr/999`, public. `main` is the only active branch.
- Current beta: `2.0.0b5`, tag `v2.0.0b5`. Fallbacks: `v2.0.0b4`,
  `v2.0.0b3`, `v2.0.0b2`, `v2.0.0b1`.
- The names (command, package, storage folders) are listed in `../AGENTS.md`.
- In December 2026 the Library was slimmed down to acquisition plus lyrics.
  Guided Maintenance, Issues, Duplicates, Metadata Repair, identity rebuild and
  manual-lock Unlock were removed on purpose. Do not re-add them without the
  owner asking.

## Product experience

```text
Browse → a → downloads while you keep browsing
```

`a` in Browse adds a song and starts its download (owner's decision, 2026-12-30).
Songs that already waited in the queue keep waiting. `l` in Browse streams a song before it is
acquired, in a player bar that every section shows. It needs the optional `mpv`.
As of 2.0.0b5 it was tested against the real site without sound only; nobody had
listened to it yet.

Library is for the songs already on disk. Its lists are tabs (`Tab`): All, New
lyrics, No lyrics, Without timing, Not recognised and Problems. Empty ones are
hidden, except the first two. `/` searches titles and lyrics together, `y` opens
the lyrics, `u` updates in New lyrics, `r` refreshes, `Enter` opens the song menu and
`m` has the rest (find lyrics, songs you don't have, check files, backups, rmpc).

Harmless actions run immediately. High-impact ones use a cancel-first
confirmation: `y` runs, `n`/Escape cancels, and initial Enter cancels.

## Search Lyrics

The search field of Library also searches lyrics already on disk, offline, from three
letters. It matches words and phrases after ignoring case, spacing and punctuation;
it is deliberately not fuzzy. The
`lyrics-search-index-v1.json` cache can be deleted at any time and rebuilds
itself, re-reading only new or changed songs. There is no CLI command for it.

## One-button Library Sync

Sync Library runs in a background worker and cannot be started twice
concurrently. It uses persisted filesystem fingerprints and the current scan to
classify library-relative MP3, FLAC, and M4A paths as:

- **unchanged** — same path, size, and nanosecond mtime; reuse safe snapshot and
  identity information and avoid redundant hashes, metadata reads, and writes;
- **new** — newly discovered current-library audio;
- **changed** — filesystem evidence changed; reread metadata and do not trust a
  stale identity merely because the relative path is the same;
- **removed** — previously active path no longer exists in the current scan.

New, changed, and currently Unknown tracks are offered to the shared
conservative catalogue matcher. Confident identities are persisted; ambiguous
or empty-result tracks remain Unknown. Normal cache expiry governs retries, so
Sync does not force every catalogue request on every run. One failed lookup does
not prevent other confident matches from being saved. A broad/offline failure
leaves local health useful and does not wipe established identities.

Removed tracks are retired with current-library bookkeeping rather than having
their historical/custom state records destructively deleted. Clearly stale
external records remain the responsibility of explicit state cleanup.

Sync refreshes displayed local lyric health but does **not** edit audio,
embedded lyrics, sidecars, audio backups, queue/history, or rmpc configuration.
It does not download music. Optional rmpc absence/failure is not a Library Sync
failure.

## Library health

Catalogue identity and lyric health are separate. A song can be fully covered
while its catalogue match is Unknown. `~` marks a follow-up and `!` is only for
real errors.

- MP3 is fully covered with synchronized embedded lyrics and its `.lrc`.
- FLAC and M4A are fully covered with embedded plain lyrics and a timed `.lrc`.

## Missing Library

`m` → **Find songs you don't have** opens this from the current Library snapshot. Catalogue
pages load in a background worker through the existing TTL cache and pagination
service. Ownership is determined only by exact confirmed `song_id` values,
including valid manual locks; titles are never used as ownership evidence.
Duplicate titles and released, live, remix, session, demo, extended, TV mix,
and numbered-version records therefore remain distinct.

The view separately reports confirmed missing recordings, local Unknown tracks,
and catalogue coverage. After a page or network failure the window says that only a
part could be read, rather than showing a falsely complete list. `/` filters the
already-loaded records without rescanning or another API search. `a` sends the
selected exact recording through the existing queue planner and durable queue;
its download then starts, like in Browse. Opening/filtering the view does not modify audio,
state, lyrics, sidecars, backups, or rmpc configuration.

## Lyric Updates

The New lyrics list in Library, which asks the site when it is opened, and
`999 lyrics-updates` compare library tracks against fresh catalogue
`lyrics`/`synced_lyrics` (`services/lyrics_updates.py`). The comparison is
against what 999 would write today: managed SYLT/USLT for MP3, the plain lyric
field for FLAC/M4A, and the adjacent `.lrc` at centisecond precision. Results
are `changed`, `timing`, `added` (site gained lyrics or the `.lrc` is missing),
`synced` (the file has only plain lyrics and the site now has synced lyrics:
an upgrade), `current`, `no_site_lyrics` (local lyrics are kept, never
removed), `not_in_catalogue`, or `failed`. A synced MP3 is never downgraded to
plain text.

Word-for-word lyrics (`lyrics/word_timing.py`, 2026-12-07): the site now
serves some `synced_lyrics` with a stamp per word
(`[00:01.62] <0:01.62>word <0:01.86>word`). David's player can't show them and
an update overwrote six line-synced `.lrc` files with them. With
`word_lyrics = "line"` (default in `config.toml`) acquisition, Library Sync,
analyse and lyric updates reduce them to line timing (one-word-per-line lyrics,
which can't be rebuilt, write no `.lrc`). When the words already match, the
update is `word_timed`: listed, never preselected, `.lrc` only, and applied
only when picked in the dialog or with `--word`. `word_lyrics = "word"` keeps
word timing everywhere. A word-timed `.lrc` on disk is offered back as line
timing ("replaces word-for-word with line timing").

Default config (`config/defaults.py`, 2026-12-10): `999` writes
`config.toml` on first start if none exists (any command except `completion`
and `config init`; an unwritable folder is ignored). It lists every option the
app reads, generated from the `Settings` defaults, all commented out so
built-in defaults still apply. An existing file is never touched except by
`999 config init --force`, which backs it up to `config.toml.bak-<time>`
first; `--print` shows the template without writing. A test keeps the option
list in step with the `Settings` fields.

Which songs are checked: tracks with a stored `song_id` whose state hash still
matches, plus tracks recognised during the check by
`services/catalogue_identity.py`. That module walks the whole catalogue once
(`/songs/?page_size=100`, about 30 requests) and recognises a file only when
the evidence points at exactly one song: (1) its hosted filename (the last part
of the record's `path`), with any known duration agreeing, duplicate filenames
resolved only by duration; or (2) its filename/title tag equal to the song's
name or one of its `track_titles`, same version and variant words, and a known
duration within tolerance + 1 s (site lengths are whole seconds), with exactly
one song left. Files cut short at the end (silence or an outro removed; the
start is never trimmed, so timestamps stay valid) still count when at least
half remains: for a unique file name always, for duplicate file names only when
no listing has the exact length and a single listing could have been cut, and
by title only when the title names a single recording. Most users' files come
from the site but have edited tags, so
the stored hash alone is not enough. Anything else is reported as "skipped: not
recognised in the catalogue".

Fetching: when every checked track already has an identity, up to 40 songs use
`/songs/{id}/` and larger sets walk the pages with early stop. Checking never
writes. Applying re-checks file and sidecar fingerprints and the state hash
(or, for a recognised track, that the file is unchanged since the check, then
records the new identity with `identity_source` = `catalogue filename` /
`catalogue title`), backs up the old lyrics, embeds, verifies with
restore on failure, writes the `.lrc` atomically, then updates the state entry
hash (manual locks stay valid) and notifies rmpc best-effort.

Library Sync identification (`library_identity.py`) tries the same catalogue
index (cached pages) before per-song searches; `catalogue_check_version` makes
previously unknown files get one immediate re-check when identification
improves.

`services/song_memory.py` gives edited and renamed files their song back by their
sound before anything is looked up, and tells which lyrics are the user's own
(see DECISIONS). Library runs this Sync by itself after reading the folder when
songs are new, edited or not remembered by sound yet.

## Session media

Browse `a` on a song without main audio downloads its session edit; its Enter menu
has the session edit and session files separately. Session media is saved in
the normal download folder (`<music>/<hosted file name>`); files in the old
`<music>/Session Edits|Studio Sessions/<era>/` location still count as already
downloaded.

## Catalogue identity and matcher

Normal discovery does not depend on historical state: unknown MP3, FLAC, and
M4A tracks can be identified through the shared backfill/matcher path. Only a
confident `song_id` and `api_name` are merged; lyric state is never fabricated.
Known compatible persisted identities are reused until file-change evidence
invalidates them.

Matching remains conservative and uses normalized titles/collaboration credits,
artist evidence, meaningful version/named-variant penalties, category evidence,
album/API-path evidence, duration tolerance, a narrow released-album duration
grace, a confidence threshold, and an ambiguity margin. Key live-shaped
regressions are:

```text
Bandit  → song_id 94107
10 Feet → song_id 94102
```

A wrong confident result is worse than Unknown. Do not weaken safeguards merely
to reduce the Unknown count.

## Manual catalogue identity

`c` in the Enter menu of Library asks which song a file is. A saved choice adds `identity_source = "manual"`
and `identity_locked = true` to the song's state entry. It survives restart,
Sync and refresh, and lyric updates use exactly that catalogue ID. The lock is
tied to the file's contents, so changed or replaced audio does not inherit it.
Press `c` again to pick a different recording.

`999 state clean` previews, backs up, and then removes only clearly stale
records of files outside the library that no longer exist.

## Media, lyrics, backups, and rmpc

- MP3, FLAC, and M4A are recursively discovered case-insensitively.
- MP3 retains ID3 USLT/SYLT behavior.
- FLAC stores plain lyrics in standard Vorbis `LYRICS`.
- M4A stores plain lyrics in standard MP4 `©lyr`.
- Synchronized external lyrics always use the exact adjacent same-basename
  `.lrc`; no format conversion or centralized lyrics output occurs.
- Media metadata mutation is preceded by backup and followed by verification;
  failure restores the original. Backups hold the old lyrics only, and the newest 30
  are kept. A full copy exists while a file is written. Full copies that older
  versions made stay until the user deletes them, and remain restorable. Downloads
  leave no backup.
- rmpc receives the actual adjacent sidecar path. Normal startup, status,
  refresh, and Sync never rewrite rmpc configuration; setup is explicit.

## State and filesystem safety

State/LRC writes are atomic. State updates retain conflict protection so an
operation does not silently overwrite a concurrently changed state file.
Restore uses safe replacement/rollback semantics. Tests install isolated HOME
and XDG paths before application imports and guard against the real home.

Never run automated library work against the user's real music directory or
real config, state, backups, queue, sidecars, or rmpc configuration.

## Doctor diagnostics

`999 doctor` is a bounded, read-only diagnostic command. It emits `PASS`,
`WARN`, and `FAIL` checks for the installed command/Python/package version,
Mutagen, configuration validity, state shape, a capped cache JSON sample,
music-directory readability and MP3/FLAC/M4A filename counts, one one-record
catalogue request, valid backup count/free storage, and optional rmpc setup.
Offline catalogue access is a warning because local features remain usable;
an invalid catalogue response is a failure.

Doctor does not hash or parse every audio file, enumerate the full catalogue,
run Library Sync, invoke rmpc/MPD, download anything, or write application
paths. `--support-report` prints sanitized JSON and `--save-report PATH`
deliberately writes it. The report excludes song lists and state contents and
redacts home paths and common credential forms by default.

## Shell completion

`999 completion bash`, `999 completion zsh`, and `999 completion fish`
generate shell-native completion from the same argparse tree used by the CLI.
Current top-level commands, nested actions, option names, fixed choices, and
path-valued options are therefore covered without maintaining separate static
command lists. The scripts bind both `999` and the legacy `juice-lyrics` name.

Completion generation exits before settings are loaded. It does not read or
write application state, access the catalogue, scan music, or alter the normal
CLI startup path. Users deliberately redirect the generated output into their
shell's completion directory and regenerate it after CLI upgrades.

## Packaging

`juice_lyrics.__version__` is the only place the version is set. `python -m
build` makes the wheel and source package; tests and docs are left out. Releases
are GitHub pre-releases with the wheel, source package and `SHA256SUMS`. Nothing
is published to PyPI. Release steps are in `BETA_RELEASE_CHECKLIST.md`.

## Known limitations

- A download cannot be cancelled part-way.
- Downloads and their lyric step handle MP3; FLAC and M4A support is for files
  already in the library.
- Rare settings, such as timeouts, are edited in `config.toml`, not in the app.
- The old `lyrics_dir` setting is read but ignored.
- Fish completion and live rmpc notification have not been tested on a real
  setup.

## What next

Collect beta feedback and fix demonstrated problems first. Keep normal Library
use centred on search, refresh and lyrics.

The owner chose a redesign of the terminal screens on 2026-12-30 (softly tinted
blocks, about ten keys, `a` starting a download at once). It was built in five
pull requests: (1) the download runner and
shared screen parts, (2) Browse and the player, (3) Downloads, (4) Library and
new lyrics, (5) Home and Settings. All five are done. Song info belongs in the Enter menu of every list, and colours
follow the terminal (owner's request, 2026-12-30). Moving in a
list should stay under 16 ms per key press at any library size.
