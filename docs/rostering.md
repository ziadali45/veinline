# Workforce rostering

`rostering` plans who works which shift, with what skill, inside
what working-time limits. A **roster** covers one period and freezes
the rules it is judged by: maximum minutes per ISO week (default
2880, 48 hours), minimum rest between shifts (660, 11 hours),
maximum shift length (720), night shifts per week (3), consecutive
nights (3), and consecutive working days (6). Each **shift** states
its **requirements** — how many holders of each competency (from
`docs/competency.md`) it needs. Staff declare **availability**
windows, and the planner records **assignments** of people to skill
slots.

Recording never refuses a merely infeasible roster. `plan` records
the whole bundle with its audit row and exits `1` with the full
violation payload when the roster cannot run as planned, so the
next planning round starts from the record of what failed. Only
unusable input exits `2`: malformed specs, inverted or sub-minute
windows, a shift with no requirement, a shift outside the period.
A roster naming an unknown staff member or competency exits `1`
and records nothing.

## Feasibility is named, not summarised

Every breach carries a stable code and the person, shift, and skill
it belongs to:

- `understaffed` / `overstaffed` — distinct assigned holders against
  the requirement; duplicates fill nothing (`duplicate_assignment`)
  and a skill the shift never asked for is `unrequired_competency`;
- `unavailable` — no merged availability window wholly contains the
  shift; `staff_inactive` for a deactivated record;
- `competency_expired`, `competency_not_yet`,
  `competency_awaiting_assessment`, `competency_untrained` — the
  holder's standing in that competency on the shift's start date,
  derived live from the competency ledger, so an assessment expiring
  mid-roster stops authorising the later shifts by itself;
- `shift_too_long`, `overlapping_shifts`, `insufficient_rest`
  (exact whole minutes; resting exactly the minimum passes);
- `weekly_hours_exceeded` — minutes split at midnight across ISO
  weeks, so a Sunday-night shift charges both weeks exactly;
- `night_shifts_exceeded` and `consecutive_nights_exceeded` — a
  night shift holds at least sixty minutes inside 23:00–06:00 UTC,
  and early-morning work belongs to the night that began the day
  before; `consecutive_days_exceeded` caps unbroken working days.

Coverage is an exact fraction of filled over required slots, filled
capped per requirement so overstaffing one bench cannot mask an
empty one. Fairness reports each person's minutes, shifts, and
nights, plus the pool's exact mean and population variance of
minutes and night shifts; someone available but unassigned counts
at zero, because dropping them would flatter the spread.

## Walkthrough

Two technicians, one bench competency, a day shift and a night
shift. The first plan understaffs the night bench and exits `1`;
the corrected plan, checked and summarised, exits `0`:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor quality-1 competency define --id COMP-TEST --title "Group and screen bench work" --area testing --method observation --validity-months 12
uv run veinline --db service.db --actor quality-1 competency staff-add --id STF-1 --operator tech-1 --name "Tess Technician"
uv run veinline --db service.db --actor quality-1 competency staff-add --id STF-2 --operator tech-2 --name "Theo Technician"
uv run veinline --db service.db --actor lead-1 competency train --id TRN-1 --staff STF-1 --competency COMP-TEST --on 2026-12-01 --trainer lead-1
uv run veinline --db service.db --actor lead-1 competency train --id TRN-2 --staff STF-2 --competency COMP-TEST --on 2026-12-01 --trainer lead-1
uv run veinline --db service.db --actor lead-1 competency assess --id ASM-1 --staff STF-1 --competency COMP-TEST --on 2026-12-02 --assessor lead-1 --outcome competent --evidence "observed bench runs"
uv run veinline --db service.db --actor lead-1 competency assess --id ASM-2 --staff STF-2 --competency COMP-TEST --on 2026-12-02 --assessor lead-1 --outcome competent --evidence "observed bench runs"
uv run veinline --db service.db --actor planner-1 rostering plan --id ROS-1 --name "Bench week" --starts-on 2026-12-28 --ends-on 2027-01-03 --shift "DAY-1|2026-12-28T07:00|2026-12-28T19:00" --shift "NIGHT-1|2026-12-28T19:00|2026-12-29T07:00" --require "DAY-1|COMP-TEST|1" --require "NIGHT-1|COMP-TEST|1" --available "STF-1|2026-12-28T00:00|2026-12-29T00:00" --available "STF-2|2026-12-28T00:00|2026-12-30T00:00" --assign "DAY-1|STF-1|COMP-TEST" --at 2026-12-24T09:30 # exit 1
uv run veinline --db service.db rostering check ROS-1 # exit 1
uv run veinline --db service.db --actor planner-1 rostering plan --id ROS-2 --name "Bench week corrected" --starts-on 2026-12-28 --ends-on 2027-01-03 --shift "DAY-1|2026-12-28T07:00|2026-12-28T19:00" --shift "NIGHT-1|2026-12-28T19:00|2026-12-29T07:00" --require "DAY-1|COMP-TEST|1" --require "NIGHT-1|COMP-TEST|1" --available "STF-1|2026-12-28T00:00|2026-12-29T00:00" --available "STF-2|2026-12-28T00:00|2026-12-30T00:00" --assign "DAY-1|STF-1|COMP-TEST" --assign "NIGHT-1|STF-2|COMP-TEST" --at 2026-12-24T09:30
uv run veinline --db service.db rostering check ROS-2
uv run veinline --db service.db --json rostering summary ROS-2
uv run veinline --db service.db rostering summary # exit 1
```

`summary` with no roster lists every roster and exits `1` while
any is infeasible — here ROS-1, the understaffed first attempt,
which stays on record beside its correction. `plan` is an audited
mutation requiring `--actor` (and the operator role when a registry
exists); `check` and `summary` are reads, and both re-judge against
today's competency ledger rather than a cached verdict.
