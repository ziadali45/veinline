# Backup, data portability, and operator roles

## Operator roles

Every mutation already requires `--actor` for the audit trail. The
operator registry turns that name into a role: `viewer` (read only),
`operator` (operational mutations), or `admin` (everything,
including the registry itself, backup/restore, and data
export/import).

Enforcement is opt-in. While no operator is registered, behaviour is
exactly as before: any non-blank `--actor` may mutate. Registering
the first operator turns enforcement on, so the first operator must
be an admin. From then on a mutating command whose actor is
unregistered, deactivated, or below the area's minimum role is
refused with `permission_denied` (exit 1). Reads are never checked,
so a viewer can always look. The last active admin cannot be
deactivated, and a deactivated name is never reused, so audit
history stays unambiguous.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor admin-1 operator add --actor-name admin-1 --role admin
uv run veinline --db service.db --actor admin-1 operator add --actor-name nurse-1 --role operator
uv run veinline --db service.db --actor admin-1 operator add --actor-name auditor-1 --role viewer
uv run veinline --db service.db operator list
uv run veinline --db service.db --actor auditor-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1991-05-05 # exit 1
```

The viewer above may list donors but not register one; `nurse-1`
(operator) may register donors but not create backups; only
`admin-1` manages operators, backups, and data movement.

## Backup and restore

`backup create` takes a consistent snapshot through SQLite's online
backup API (safe while the database is in WAL mode, unlike copying
the file) and writes a manifest sidecar, `service-backup.db.manifest.json`,
recording the schema version, per-table row counts, size, creator,
and the snapshot's SHA-256. Both files are owner-only (`0600`), like
the database: a backup carries every donor record with it. An
existing backup is never overwritten without `--force`.

`backup verify` re-checks integrity, foreign keys, schema-version
compatibility (a backup from a newer schema is refused), and the
manifest against the bytes on disk. A backup that fails is a
negative answer: exit 1 with the problem list, in text or `--json`.
A missing backup file is exit 2.

`backup restore` verifies first, refuses an existing target without
`--force`, and replaces the target atomically, owner-only, clearing
any stale WAL sidecars of the old database. Stop other operators
before restoring onto a live database; no audit row is written into
the restored database, because that would change the state being
restored.

```bash
uv run veinline --db service.db --actor admin-1 backup create service-backup.db
uv run veinline --db service.db backup verify service-backup.db
uv run veinline --db service.db --actor admin-1 backup restore service-backup.db --to restored.db
uv run veinline --db restored.db donor list
```

## Data export and import

`data export` writes selected registries as JSON lines, one record
per line, tagged `veinline-export/1`, owner-only. The portable set
is deliberately bounded to donors, hospitals, and storage
locations — the registries a service re-creates when it moves
systems. Transactional history (donations, units, orders, issues)
travels in a whole-database backup instead, where foreign keys and
audit rows stay consistent rather than being replayed record by
record.

`data import` validates every line strictly through the domain
validators (exact fields, exact types, known schema tag), refuses
duplicate identifiers inside the file or against the database, and
inserts all-or-nothing in one transaction: a refused import changes
nothing. Statuses are preserved as exported. `--dry-run` validates
and reports the would-insert counts without writing.

```bash
uv run veinline --db service.db --actor admin-1 data export registries.jsonl
uv run veinline --db fresh.db --actor admin-1 data import registries.jsonl --dry-run
uv run veinline --db fresh.db --actor admin-1 data import registries.jsonl
uv run veinline --db fresh.db donor list
uv run veinline --db service.db --actor admin-1 operator deactivate auditor-1
uv run veinline --db service.db operator list
```

Use `--entity donor` (repeatable) on export to select a subset.
There are no secrets in the database to leak: the registry stores
actor names and roles only, never credentials, so backups and
exports contain operational records and nothing else — which is
still health data, hence the owner-only permissions throughout.
