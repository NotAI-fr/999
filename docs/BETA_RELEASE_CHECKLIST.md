# 999 release checklist

Merging to `main`, tagging and publishing each need the owner's explicit
approval. Never test against real music or real 999 folders.

## Before merging

- [ ] `juice_lyrics.__version__`, `tests/test_packaging.py`, the README install
      command and the changelog all name the new version.
- [ ] The changelog heading has the release date instead of `Unreleased`.
- [ ] These pass from a clean checkout:

```bash
pytest -q
python -m compileall -q src
git diff --check
python -m build
```

- [ ] The wheel and the source package each install in a new environment outside
      the checkout, and `999 --version`, `999 --help`, `juice-lyrics --version`,
      `999 doctor` and the TUI work from both.
- [ ] The packages contain no tests, caches, secrets or personal paths.
- [ ] The GitHub `Verify` check passes.

## Releasing

The README points at the new tag, so do this right after merging.

- [ ] Create and push an annotated tag on the merge commit.
- [ ] Build from the tag and write `SHA256SUMS`.
- [ ] Create a GitHub **pre-release** with the wheel, source package and
      `SHA256SUMS`.
- [ ] Install with the README command in a temporary home and run `999 doctor`.

## Stop if

Tests fail, versions disagree, or a test that changes files cannot prove its
backup and restore. Never move an existing tag: fix a bad beta with a new
version.
