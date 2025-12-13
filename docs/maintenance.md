# Equipment maintenance: schedules, breakdowns, parts, contracts

The equipment register says when a check falls due; `maintenance`
plans the recurring work behind those dates. Preventive and
calibration intervals are fixed per equipment class, so a schedule's
next due date is always its last completion plus the class interval
— never a date somebody typed:

| Class | Preventive | Calibration | Due-soon lead | Grace |
| --- | --- | --- | --- | --- |
| analyser | 30 days | 90 days | 7 days | 3 days |
| centrifuge | 90 days | 180 days | 14 days | 7 days |
| fridge / freezer | 180 days | — | 21 days | 14 days |
| other | 365 days | — | 30 days | 30 days |

Calibration schedules exist only for centrifuges and analysers, the
classes whose readings are calibration claims. A schedule is
`scheduled`, `due_soon` inside its lead, `due_today` (not overdue),
`overdue` inside grace, or `overdue_beyond_grace`. Completing a
schedule with a pass advances it by the class interval and moves the
register due date in the same write; a fail quarantines the asset
and leaves both due dates standing, so the chase continues.
`maintenance schedule` and `maintenance calibration` print in full
and exit 1 while anything is overdue.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor engineer-1 equipment add --id EQ-1 --kind analyser --serial AN-1 --location "Lab 2" --calibration-due 2026-12-20 --maintenance-due 2027-01-15
uv run veinline --db service.db --actor engineer-1 maintenance plan --id SCH-1 --equipment EQ-1 --task preventive --last-done 2026-11-20
uv run veinline --db service.db --actor engineer-1 maintenance plan --id SCH-2 --equipment EQ-1 --task calibration --last-done 2026-09-25
uv run veinline --db service.db maintenance schedule --on 2026-12-24 # exit 1
uv run veinline --db service.db maintenance calibration --on 2026-12-24 # exit 1
uv run veinline --db service.db --actor engineer-1 maintenance complete SCH-1 --outcome pass --completed-on 2026-12-24
uv run veinline --db service.db --actor engineer-1 maintenance complete SCH-2 --outcome pass --completed-on 2026-12-24 --notes "within spec"
uv run veinline --db service.db maintenance schedule --on 2026-12-24
uv run veinline --db service.db maintenance calibration --on 2026-12-24
```

A breakdown ledgers downtime exactly: reported, responded, and
restored instants must be whole minutes apart, an open breakdown
quarantines its asset at once, and overlapping breakdowns on one
asset are refused. A restored major or critical breakdown records
its root cause. `maintenance breakdown` reports exact reliability
over a window — MTBF is uptime per failure, MTTR is downtime per
*closed* failure (an open one cannot flatter repair time), and
availability is uptime over fleet capacity, all as exact fractions,
with downtime split by severity and failure mode and priced at
`--cost-per-hour-minor`. It exits 1 while any breakdown is open.

Spare parts are held for one equipment class against a reorder
level: at or below it the part is `low` (zero is `out`), and the
suggested order restores twice the reorder level plus one. Using a
part consumes stock against a breakdown of the class it fits and
refuses to go negative. Service contracts promise a response time
and preventive visits per year; compliance judges response breaches
(an unanswered breakdown breaches) and visits actually completed
against the pro-rated promise, capped at 1 so extra visits bank no
credit. Overlapping contracts on one asset are refused, and a
contract inside 30 days of its end reads `expiring`.

```bash
uv run veinline --db service.db --actor engineer-1 maintenance breakdown-record --id BRK-1 --equipment EQ-1 --failure-mode sensor --severity critical --reported-at 2026-12-24T08:00 --responded-at 2026-12-24T08:30
uv run veinline --db service.db maintenance breakdown --on 2026-12-24 --window-days 1 --cost-per-hour-minor 6000 # exit 1
uv run veinline --db service.db --actor engineer-1 maintenance part-add --id PART-1 --equipment-kind analyser --part-code LAMP-9 --description "analyser lamp" --quantity 1 --reorder-level 2 --unit-cost-minor 4500 --lead-time-days 7
uv run veinline --db service.db maintenance parts # exit 1
uv run veinline --db service.db --actor engineer-1 maintenance part-use PART-1 --breakdown BRK-1 --quantity 1 --at 2026-12-24T09:30
uv run veinline --db service.db --actor engineer-1 maintenance breakdown-restore BRK-1 --restored-at 2026-12-24T10:00 --root-cause "sensor drift"
uv run veinline --db service.db maintenance breakdown --on 2026-12-24 --window-days 1 --cost-per-hour-minor 6000
uv run veinline --db service.db --actor engineer-1 maintenance contract-add --id CON-1 --equipment EQ-1 --provider "Acme Medical" --coverage full --starts-on 2026-01-01 --ends-on 2026-12-31 --response-hours 4 --visits-per-year 12 --annual-cost-minor 1200000
uv run veinline --db service.db maintenance contracts --on 2026-12-24 # exit 1
uv run veinline --db service.db maintenance summary --on 2026-12-24 --window-days 30 --cost-per-hour-minor 6000 # exit 1
```

`maintenance summary` is the fleet position in one payload —
overdue schedules and calibrations, open breakdowns, reliability
and downtime cost, contract compliance, and low parts — exiting 1
while anything needs attention. Retired equipment is refused new
schedules, breakdowns, and contracts, and is never chased.
