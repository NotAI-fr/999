# 999 agent handoff

Start with [docs/PROJECT_STATE.md](docs/PROJECT_STATE.md). It is the current
state of the app. Use `PROJECT_CONTEXT.md` for durable product context and
the other `docs/` files for architecture, decisions, and user behavior.

## Identity and purpose

- Product and primary command: `999`
- Legacy command alias: `juice-lyrics` (keep it working)
- Python package: `juice_lyrics` (internal only)
- Distribution: `999` (was `juice-wrld-lyrics`)
- XDG storage namespace: `999`. Legacy `juice-lyrics` folders are adopted by
  an in-place rename plus symlink in `config.settings.storage_dir`; never
  duplicate or copy user data, and keep that fallback working.
- Current beta release: `2.0.0b5` / tag `v2.0.0b5`
- Previous fallback releases: `2.0.0b4`, `2.0.0b3`, `2.0.0b2` and `2.0.0b1`
- Active development branch: `main`
- Purpose: a Linux CLI/TUI for a local Juice WRLD library, catalogue browsing,
  safe lyric maintenance, downloads, backups, and optional rmpc integration.

## Non-negotiable safety rules

- Never let automated tests touch the user's real music, config, state,
  backups, queue, sidecars, or rmpc configuration.
- Tests that use application paths must isolate `HOME`, `XDG_CONFIG_HOME`,
  `XDG_DATA_HOME`, and `XDG_CACHE_HOME`. Preserve the guard in
  `tests/conftest.py`.
- Never run automated library operations against a developer's real music
  directory.
- Preserve atomic state/LRC writes, backup-before-media-mutation, restore
  rollback, state-conflict checks, and newest-30 retention of lyric backups. Never
  remove backups with full copies of songs without the user asking for it.
- Wrong confident catalogue matches are worse than `Unknown`. Do not weaken
  matcher thresholds, version/variant safeguards, duration rules, or ambiguity
  handling without a reproduced generic bug and regression tests.
- Automatic Sync, backfill, refresh, and cache changes must not overwrite a valid file-bound manual identity lock.
- Preserve downloader destination checks, `.part` handling, response/content
  validation, checksums, resume safety, and atomic finalization.
- Do not make normal Sync modify audio, lyrics, backups, downloads, or rmpc
  configuration.
- The local lyrics-search index is rebuildable cache data only. Search and
  indexing stay offline and must never modify media, sidecars, state, backups,
  downloads, catalogue identity, or rmpc configuration.

## Supported media and lyrics

- MP3: native discovery/metadata, ID3 USLT/SYLT, adjacent timed `.lrc`.
- FLAC: native discovery/metadata, plain Vorbis `LYRICS`, adjacent timed `.lrc`.
- M4A: native discovery/metadata, plain MP4 `©lyr`, adjacent timed `.lrc`.
- No conversion occurs. `sidecar_lrc_path(audio_path)` is authoritative.
- The deprecated `lyrics_dir` may load for compatibility but cannot redirect
  new output.

## Development entry points

- TUI/CLI: `.venv/bin/999`
- CLI: `src/juice_lyrics/cli.py`
- TUI: `src/juice_lyrics/tui/app.py`, `src/juice_lyrics/tui/screens/`
- Incremental Library Sync: `src/juice_lyrics/services/library_index_sync.py`
- Status/maintenance: `src/juice_lyrics/services/library_status.py` and
  `library_sync.py`
- Read-only diagnostics/support reports: `src/juice_lyrics/services/doctor.py`
- Offline local lyrics search: `src/juice_lyrics/services/lyrics_search.py`
- Shell completion generation: `src/juice_lyrics/services/shell_completion.py`
- Matching/identity: `src/juice_lyrics/library/matching.py` and
  `src/juice_lyrics/services/library_identity.py`
- Preview playback: `src/juice_lyrics/services/preview.py`,
  `src/juice_lyrics/lyrics/timeline.py` and `src/juice_lyrics/playback/` (no Textual imports)
- Running downloads: `src/juice_lyrics/services/download_runner.py` (no Textual imports)
- State: `src/juice_lyrics/state.py`
- Media/sidecars/backups: `src/juice_lyrics/library/media.py`,
  `src/juice_lyrics/lyrics/sidecar.py`, `src/juice_lyrics/backup/manager.py`

## Verification

Use focused tests while developing, then one full run before declaring a code
milestone complete:

```bash
pytest -q tests/test_library_index_sync.py tests/test_tui_library.py
pytest -q
python -m compileall -q src
git diff --check
```

For packaging milestones, build with `python -m build` and clean-install both
the wheel and sdist in temporary environments outside the checkout. Never test
installation by replacing the user's real pipx environment.
For release preparation, follow `docs/BETA_RELEASE_CHECKLIST.md`. Do not merge
to `main`, create a tag/release, or publish a package without explicit approval.

Normal Library use is `999` → Library. Use `/` to search songs and
lyrics, `Tab` for the next list, `r` to refresh, Enter for the song menu,
`m` for more, and `?` for Help. Common safe routine work should be automatic/simple;
ambiguous or destructive work requires an explicit user decision.
The Library was deliberately slimmed down in December 2026: guided
Maintenance, Issues, Duplicates, Metadata Repair, catalogue identity rebuild
and manual-lock unlock were removed because the core use is acquisition plus
lyrics. Do not re-add them without the owner asking. Downloads must still skip
media the user already has.

## Roadmap discipline

The current roadmap is in `docs/PROJECT_STATE.md`. Keep
normal Library UX centered on search, refresh, and lyrics; keep
repair/recovery tools secondary. After substantial milestones, update
`docs/PROJECT_STATE.md` and any directly affected user documentation.
