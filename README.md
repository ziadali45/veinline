# Veinline

Veinline is a command-line operations system for a blood transfusion
service. It follows a unit of blood from donor registration through
donation, component preparation, laboratory testing, storage,
allocation to a hospital order, issue, and final traceability — with an
audit record for every mutation.

## Quick start

```bash
uv sync --locked
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db donor list
uv run veinline compat check --donor O- --recipient AB+ --component red_cells
```

Add `--json` to any command for machine-readable output. Exit codes are
stable: `0` answered, `1` negative or partial answer, `2` unusable
input or environment.

## Design

- SQLite storage, one transaction boundary per multi-row write, database
  files created `0600`.
- Typed errors with stable codes; invalid input fails loudly and is
  never silently clamped, defaulted, or skipped.
- Compatibility derived from antigen/antibody rules, not a hand-typed
  table.
- Every mutation requires a non-blank `--actor` and writes an audit row
  in the same transaction.

See `docs/architecture.md` for the layering and `SECURITY.md` for the
security model.
