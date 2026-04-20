# Blood shortage playbook

`shortage` judges one stock cell at a time — a component type and
blood group at one site — by exact days of cover: issuable units
divided by exact daily use. Cover, ratios, and gaps are exact
fractions in `--json`, never floats; zero daily use is unbounded
cover, not zero days. Thresholds are policy per component, because
a platelet shelf lives days while frozen plasma lives a year:

| Component | Red below | Amber below | Exit margin |
|---|---|---|---|
| whole blood, red cells | 3 days | 5 days | 1 day |
| platelets | 2 days | 3 days | 1/2 day |
| plasma, cryoprecipitate | 7 days | 14 days | 2 days |

Floors are exclusive: exactly 5 days of red cells is green.
Escalation is immediate, but de-escalation has hysteresis so a
level does not flap on one delivery: leaving a level needs the
floor plus the exit margin, and a cell steps down only one level
per assessment, so red never jumps straight to green. The previous
level is chained from the cell's latest recorded assessment — it
is never supplied by the caller — and an assessment dated before
that latest one is refused.

The worked example: 40 issuable O- red-cell units at exactly
10/day is 4 days of cover, amber, 10 units short of green and
20 short of the 6-day amber exit. Recording it succeeds and is
audited, but exits `1` with the full payload, including the
prescribed playbook and elective guidance (amber: elective cases
needing over 2 units of the cell need consultant review):

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor ops-1 shortage assess --id SH-1 --site Central --component-type red_cells --blood-group O- --available 40 --daily-use 10 --at 2026-12-26T09:00 # exit 1
uv run veinline --db service.db --json shortage summary SH-1 # exit 1
```

## Playbook actions and the communication log

Each level prescribes actions with an owner and cadence. Amber
prescribes a targeted group appeal, an inter-site transfer request,
hospital notification, elective triage review, and twice-daily
stocktake. Red adds a general donor appeal, elective deferral of
non-urgent cases needing the cell, and emergency stock review,
with transfers and stock review every 6 hours. Green prescribes
daily stocktake and a stand-down notice. Recording an action
outside the assessment level's playbook is refused
(`action_not_in_playbook`, exit `1`); unit-moving kinds must state
whole units, and hospital-facing kinds must name the hospital and
channel (`phone`, `email`, `portal`, `meeting`) — those entries
are the hospital communication log, with acknowledgement tracked.

```bash
uv run veinline --db service.db --actor ops-1 shortage action SH-1 --id ACT-1 --kind targeted_group_appeal --units 10 --at 2026-12-26T10:00 # exit 1
uv run veinline --db service.db --actor ops-1 shortage action SH-1 --id ACT-2 --kind hospital_notification --hospital General --channel phone --acknowledged --at 2026-12-26T10:30 # exit 1
uv run veinline --db service.db shortage summary SH-1 # exit 1
```

`shortage summary ASSESSMENT-ID` shows the cell, its actions, the
communication log separately, and the prescribed steps still
missing. It also carries a transfer plan: current cells at other
sites may offer only their surplus above their own green floor,
exact-group and compatible substitute groups both count (an O-
red-cell cell has no substitute; an A+ cell can draw on O-, O+,
and A-), largest surplus first, with the exact remaining gap and
the level the delivery would record after hysteresis. The payload
names substitute groups, whether the cell is a universal-donor
cell, and exact units left after one day at daily use.
`assess` and `action` are audited mutations; `summary` is a read
and needs no `--actor`.

## Hysteresis in practice

A delivery taking the cell to 55 units is 11/2 days — raw green,
but inside amber's hysteresis band, so the level is held at amber
(`direction: held`) until cover reaches the 6-day exit at
60 units. Standing down is then itself a recorded communication:

```bash
uv run veinline --db service.db --actor ops-1 shortage assess --id SH-2 --site Central --component-type red_cells --blood-group O- --available 55 --daily-use 10 --at 2026-12-26T15:00 # exit 1
uv run veinline --db service.db --actor ops-1 shortage assess --id SH-3 --site Central --component-type red_cells --blood-group O- --available 60 --daily-use 10 --at 2026-12-26T21:00
uv run veinline --db service.db --actor ops-1 shortage action SH-3 --id ACT-3 --kind stand_down_notice --hospital General --channel email --acknowledged --at 2026-12-26T21:30
```

## Red cells and current standing

A second cell at 20 units is 2 days, red: non-urgent elective
cases needing it are deferred, and the payload states the exact
gaps (10 units to amber, 30 to green, 20 to clear red's exit).
`shortage summary` with no identifier reports current standing —
the latest assessment per cell, worst first — with green/amber/red
counts, total units to green, a per-component rollup,
unacknowledged communications, and how many alerting cells still
have prescribed playbook steps unrecorded. It exits `1` while any
current cell is amber or red; `--site`, `--component-type`,
`--blood-group`, and `--level` narrow the scope, and
`--limit`/`--offset` page the cell list without changing the
aggregates.

```bash
uv run veinline --db service.db --actor ops-1 shortage assess --id SH-4 --site Central --component-type red_cells --blood-group A+ --available 20 --daily-use 10 --at 2026-12-26T21:00 # exit 1
uv run veinline --db service.db --actor ops-1 shortage action SH-4 --id ACT-4 --kind elective_deferral --at 2026-12-26T21:15 # exit 1
uv run veinline --db service.db --json shortage summary # exit 1
```
