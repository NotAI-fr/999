# Project context

This file records durable human and product context. For the current technical
checkpoint and roadmap, read `docs/PROJECT_STATE.md`.

## Target environment and audience

- Primary platform: Linux; development and acceptance have primarily used Arch
  Linux.
- The product is designed for lightweight keyboard-first CLI/TUI workflows and
  optional MPD/rmpc integration.
- Users should not need Python knowledge or internal terms such as job UUIDs,
  SYLT frames, or state records.
- Defaults and error messages should be safe, direct, and understandable.

The default local collection is under `~/Music/Juice WRLD`, but every path is
configurable. Automated work must never touch a developer's real library or
XDG state. Tests use temporary HOME/XDG roots.

## Product identity

- Product and primary executable: `999`
- Distribution: `999` (was `juice-wrld-lyrics`)
- Storage namespace: `999` (was `juice-lyrics`)
- Legacy executable: `juice-lyrics` (kept as an alias)
- Python package: `juice_lyrics` (internal only)

Legacy `juice-lyrics` XDG folders are renamed to `999` in place on first start,
with a symlink left at the old name. Never create a second state tree or copy
user data.

## Product principles

The core download journey is:

```text
Browse → a → downloads while you keep browsing
```

The normal local-library action is Library → `r` → **Refresh Library**.

```text
common safe routine work → automatic/simple
ambiguous/destructive work → explicit user decision
```

Keep the TUI simpler than the CLI. The CLI remains useful for scripting,
diagnostics, and unusual recovery. Do not replace MPD/rmpc with a custom player.

## Durable safety decisions

- Preserve embedded lyrics and adjacent synchronized `.lrc` files.
- Never invent timestamps or treat untimed text as synchronized lyrics.
- Never convert MP3, FLAC, or M4A audio.
- The finalized audio path controls the sidecar path; deprecated `lyrics_dir`
  cannot redirect new writes.
- Back up before in-place media metadata mutation and verify afterward.
- Backups hold the old lyrics only; keep the newest 30. Never remove older full copies
  unless the user asks, and keep historical manifests restorable.
- Matching is conservative: wrong confident identity is worse than Unknown.
- Normal startup and Library Sync never rewrite rmpc configuration.
- Acquisition is explicit; adding to the queue does not start downloading.

Detailed architecture, decisions, user behavior, and history live in
`docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/USER_GUIDE.md`, and
`docs/CHANGELOG.md`.
