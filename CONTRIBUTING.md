# Contributing

```bash
uv sync --locked
uv run pytest
uv run ruff check src tests scripts
uv run mypy src/veinline
uv run python scripts/duplication.py
```

Rules that keep the codebase honest:

- Every commit is one self-contained change with the tree green.
- Tests assert outcomes — exact values, error codes, exit codes — not
  shapes or counts.
- Invalid input fails loudly with a typed error; never clamp, default,
  or silently skip.
- Style is compact: calls packed onto one or two lines within 100
  characters. There is deliberately no `ruff format` gate; its
  one-argument-per-line output fights the duplication ratchet.
- No duplicated logic: search for an existing helper before adding one,
  and delete superseded code in the commit that replaces it.
- Documentation must match the parser and the code; if a flag changes,
  the docs change in the same commit.
- Working notes live outside the repository. Internal note files,
  credentials, logs, and databases are git-ignored and guarded by a
  hygiene test.
