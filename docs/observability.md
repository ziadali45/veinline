# Observability: health, Prometheus metrics, Sentry errors

Veinline is a one-shot CLI, not a server: there is no HTTP endpoint
to scrape and no daemon to probe. Observability is three real
signals an operator schedules or opts into — a read-only health
verdict, Prometheus exposition counted from the live database, and
opt-in Sentry capture of unhandled exceptions. Nothing is emitted
anywhere unless the operator runs a command or sets the one
environment variable below.

## Health check

`health check` opens the database file read-only and judges real
state: `PRAGMA integrity_check`, foreign-key violations, the
applied schema version against this build's, journal mode, page
and freelist counts, per-table row counts, and audit/backup
recency. It never migrates or repairs the file it checks, so a
corrupt, tampered, or stale database is reported — `ok` (exit 0),
`degraded` (exit 1: schema behind this build, stale audit/backup,
journal not WAL, freelist bloat), or `failed` (exit 2: integrity
or foreign keys broken, schema missing or newer than this build,
file missing or unreadable) — with exact stable reason strings.
See `docs/health.md` for the full verdict table.

## Prometheus metrics

`health metrics --prometheus` prints Prometheus text exposition
whose gauges are counted read-only from the actual database at
that instant: `veinline_donors`, `veinline_donations`,
`veinline_units{status="…"}` for every component status
(zero-filled), `veinline_open_orders`, `veinline_total_orders`,
`veinline_pending_recalls`, `veinline_pending_recall_units`,
`veinline_open_lookbacks`, `veinline_audit_rows`, and
`veinline_schema_version`. Because the process lives for one
command, these are gauges set from `COUNT` queries, not counters
accumulated since startup. Schedule the command and feed the
output to a textfile collector or Pushgateway; on a missing or
corrupt database it exits 2 with a coded error instead of
printing zeros that look like an empty service. `--prometheus`
and `--json` are mutually exclusive output formats.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db health check # exit 1
uv run veinline --db service.db --actor admin-1 backup create service-backup.db
uv run veinline --db service.db health check
uv run veinline --db service.db health metrics --prometheus
uv run veinline --db service.db --json health metrics
```

## Sentry error tracking (opt-in)

Error tracking is off unless the operator sets
`VEINLINE_SENTRY_DSN` — the only environment variable the
application reads. Unset or blank, no Sentry client is created
and nothing leaves the machine. When set, unhandled exceptions
(bugs, not coded domain answers such as `donor_not_found`) are
captured with `sentry-sdk`, tagged with the Veinline release,
and the operator still gets a stable coded exit
(`error [internal_error]: …`, exit 2) instead of a traceback.
Frame variables, `sys.argv`, breadcrumbs, and user info are
scrubbed before sending, because CLI locals and arguments can
carry donor identifiers; tracing is disabled. A malformed DSN
fails loudly with `error [invalid_sentry_dsn]` rather than
silently disabling the tracking the operator asked for.

```sh
# Placeholder only: substitute the DSN of a Sentry project you own.
export VEINLINE_SENTRY_DSN="https://<public-key>@<sentry-host>/<project-id>"
uv run veinline --db service.db health check
```

Veinline does not load a `.env` file itself. `.env.example` in
the repository root documents the single real variable as a
template for your shell profile, systemd `EnvironmentFile`, or
container environment; copy it, fill in your own DSN, and keep
the filled copy out of version control (`.env*` is git-ignored
except the example).

Structured log lines (`structlog`) for mutations go to stderr as
before and are independent of both signals above.
