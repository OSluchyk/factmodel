# Entries of the next release

One file per change, so that two changes never edit the same lines. Name it after the branch without its type: `bug/results-file-errors` writes `changelog.d/results-file-errors.md`. Do not edit `CHANGELOG.md` for a change.

A file holds one entry, or several, in the form they have in `CHANGELOG.md`: what changed and why.

```text
- **The main point in one sentence (#17).** What was wrong, and what is right now.

  What changes for a model that exists: ...
```

For a release, `uv run python scripts/release/changelog.py <version> <date>` moves the files, in the order of their names, and whatever stands under `## Unreleased` into the section of the version, and deletes the files.
