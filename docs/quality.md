# Quality: nonconformances, CAPA, and controlled documents

The quality system records anything that did not go as the procedure
said. A nonconformance is raised against an area (`collection`,
`testing`, `inventory`, `dispatch`, `clinical`, or `other`) at a
severity (`minor`, `major`, or `critical`), optionally linked to the
record it concerns — a donation, a unit, a shipment — by entity type
and identifier. It moves `open` → `under_investigation` →
`capa_planned` → `closed`; investigation comes before closure, and a
closed record never reopens (a recurrence is a new nonconformance
linked back to the old one).

Corrective and preventive actions (CAPA) answer a nonconformance.
Planning one requires a recorded root cause, and adding the first
action moves the record to `capa_planned`. An action moves `planned`
→ `in_progress` → `done` → `verified`: done is not finished, because
verification records how effectiveness was checked, by whom, and
when. Closure is refused while any action is unverified, and a
critical nonconformance additionally requires at least one corrective
action — a preventive-only answer leaves the actual harm unaddressed.
A minor or major record may close on the investigation alone when no
action is warranted, but never without a root cause.

Controlled documents (SOPs, forms, policies) are registered by
identifier and dotted version, `draft` or `effective`, each with a
review due date. Superseding an effective document registers the new
version and retires the old one in the same transaction, linked by
the supersedes chain, so work done under the old version stays
traceable to the procedure then in force.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor tech-1 quality raise --id NC-1 --area testing --severity critical --description "analyser QC skipped" --reported-at 2026-12-24T09:30 --linked-type donation --linked-id DON-1
uv run veinline --db service.db quality list --status open
uv run veinline --db service.db --actor quality-1 quality investigate NC-1 --root-cause "rota gap left the bench single-staffed"
uv run veinline --db service.db --actor quality-1 quality capa-add --id CAPA-1 --nonconformance NC-1 --kind corrective --description "retrain bench staff on QC" --owner quality-1 --due 2027-01-10
uv run veinline --db service.db --actor quality-1 quality capa-add --id CAPA-2 --nonconformance NC-1 --kind preventive --description "add QC check to the rota handover" --owner quality-1 --due 2027-01-20
uv run veinline --db service.db --actor quality-1 quality document-add --id SOP-QC-01 --title "Analyser QC" --version 2.1 --effective 2026-12-01 --review-due 2027-01-05
```

## Overdue chase

`quality overdue` lists CAPA actions past their due date that are not
yet verified (a done-but-unverified action still chases: the due
date promised a checked fix) and effective documents past their
review date. Drafts and superseded versions do not chase. While
anything is overdue the report prints in full and exits `1`, so a
scheduled check can alert on the exit code alone; `--on` sets the
as-of date.

```bash
uv run veinline --db service.db quality overdue --on 2027-01-15 # exit 1
uv run veinline --db service.db --actor quality-1 quality document-supersede SOP-QC-01 --id SOP-QC-02 --version 3.0 --effective 2027-01-16 --review-due 2028-01-16
uv run veinline --db service.db quality documents --status effective
```

## Verifying and closing

```bash
uv run veinline --db service.db --actor quality-1 quality capa-progress CAPA-1 --status done --at 2027-01-16T09:30
uv run veinline --db service.db --actor quality-1 quality capa-progress CAPA-2 --status in_progress --at 2027-01-16T10:00
uv run veinline --db service.db --actor quality-1 quality capa-progress CAPA-2 --status done --at 2027-01-19T09:30
uv run veinline --db service.db --actor quality-2 quality capa-verify CAPA-1 --effectiveness "QC log complete for 30 days" --at 2027-02-15T09:30
uv run veinline --db service.db --actor quality-2 quality capa-verify CAPA-2 --effectiveness "handover checklist in use at audit" --at 2027-02-15T10:00
uv run veinline --db service.db --actor quality-1 quality close NC-1 --at 2027-02-15T11:00
uv run veinline --db service.db quality show NC-1
uv run veinline --db service.db quality summary --on 2027-02-15
uv run veinline --db service.db quality overdue --on 2027-02-15
```

`quality summary` counts nonconformances by area, severity, and
status, with unverified and overdue CAPA and effective documents
past review — the numbers a quality review meeting starts from.
Every mutation requires `--actor` and writes its audit row in the
same transaction as the change. Closure refused by the CAPA rules
exits `1`; unusable input (an unknown area, a malformed date, a
version that is not dotted numbers) exits `2`.
