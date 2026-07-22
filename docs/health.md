# Operational health and metrics

`health check` answers one question for scripts and operators alike:
can this database be trusted right now, and if not, exactly why? It
opens the database file **read-only** and never migrates, repairs, or
audits it — checking health must not change the thing being checked,
and a corrupt file must be reported, not rejected before the report.
No `--actor` is needed; both health commands are reads.

The check gathers database integrity (`PRAGMA integrity_check`),
foreign-key violations, the schema version against this build's,
journal mode, page count and freelist, per-table row counts, and how
recently the audit trail and the last recorded backup
(`backup.create` audit row) were written. It also probes the
environment the service runs in: the database directory and the
system temp directory must accept a scratch file (created and
removed by the probe), and free disk space on the database volume
is read. The verdict is one of:

- `ok` (exit 0) — nothing wants attention.
- `degraded` (exit 1) — serving, but something wants attention: the
  schema is behind this build, the journal is not WAL, more than a
  quarter of pages are freelist holes, the audit trail / last
  backup is missing or older than seven days, the temp directory
  rejects writes, or free disk space falls below 100 MiB.
- `failed` (exit 2) — do not trust it: integrity or foreign keys are
  broken, the schema is newer than this build (or absent), the
  file is missing or unreadable, or the database directory rejects
  writes (the service could not record the next donation).

Every applicable reason is listed, worst first, as a stable string
(`backup_never_recorded`, `schema_behind_build: 27 < 28`,
`freelist_ratio_high: 13/50 of pages free`,
`data_dir_not_writable: …`, `disk_free_low: … bytes free`, …) in text and `--json`
alike, so one run tells you everything to fix.

A fresh service is degraded until its first backup exists — that is
the check doing its job:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db health check # exit 1
uv run veinline --db service.db --actor admin-1 backup create service-backup.db
uv run veinline --db service.db health check
uv run veinline --db service.db --json health check
```

`--at` pins the instant recency is judged against (default: now),
which is how a scheduled check replays yesterday's verdict. A
missing or corrupt `--db` file is `failed` with exit 2 and a
`database_missing:` / `database_unreadable:` reason; the check does
not create the file it was asked about.

## Metrics snapshot

`health metrics` is the exact-count companion: donors, donations,
component units by every status (zero-filled, never a missing key),
open versus total hospital orders, pending recalls (recalls with a
sibling unit still quarantined awaiting disposition, plus that unit
count), open lookback cases, and audit rows. Ratios —
`available_share`, `open_order_share`, `donations_per_donor` — are
exact fractions in JSON (`{"fraction": "1/2", "numerator": 1,
"denominator": 2, "decimal": "0.5"}`), `null` when the denominator
is zero rather than a rounded float or a divide-by-zero.

```bash
uv run veinline --db service.db health metrics
uv run veinline --db service.db --json health metrics
```

Metrics on a missing or corrupt database cannot invent counts, so
it exits 2 with `database_missing` / `database_unusable` instead of
printing zeros that look like an empty service.

`health metrics --prometheus` renders the same live counts (plus
the applied schema version) as Prometheus text exposition —
`veinline_donors`, `veinline_units{status="…"}`,
`veinline_open_orders`, `veinline_audit_rows`,
`veinline_schema_version`, and companions — for a scheduled
textfile-collector or Pushgateway feed. See
`docs/observability.md`.
