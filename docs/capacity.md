# Donor centre capacity planning

`capacity` plans a donor centre over a period: how many sessions run,
how long each opens, the chairs and beds, how long a donor occupies
each plus turnaround between donors, and the nurses, screeners, and
medical officers rostered with the minutes each spends per donor.
Throughput is exact integer arithmetic per session — minutes left at
the end of a session cannot be carried into the next, so every
capacity floors per session before scaling by the session count.
Chairs and beds work in parallel, so station capacity is their sum;
each staff group's capacity is a ceiling over that sum, and the
smallest of the four is the effective capacity and the named
bottleneck (staff win ties, because adding chairs cannot fix them).
Demand coverage, shortfall share, staff-to-station ratios, and
expected usable yield are exact fractions in `--json`, never floats.

The worked example: 20 sessions of 360 minutes, 10 chairs at
35 + 10 turnaround minutes (45-minute cycle, 8 donors per chair per
session) and 4 beds at 80 + 10 (90-minute cycle, 4 per bed) give
1600 + 320 = 1920 station places. Nurses (8 × 360 ÷ 15 × 20 = 3840),
screeners (2160), and medical officers (2880) all clear that, so
stations bind. Against demand of 2000 donations the gap is 80,
coverage is exactly 24/25, and at a 9/10 usable yield the expected
usable output is 1728. Recording a short plan still succeeds — the
plan is stored and audited — but exits `1` with the full payload:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor ops-1 capacity plan --id CAP-1 --centre "Central Donor Centre" --period-days 28 --sessions 20 --session-minutes 360 --chairs 10 --beds 4 --nurses 8 --screeners 3 --medical-officers 2 --demand 2000 --at 2026-12-26T09:00 # exit 1
uv run veinline --db service.db --json capacity summary CAP-1 # exit 1
```

Defaults are `--chair-minutes 35`, `--bed-minutes 80`,
`--turnaround-minutes 10`, `--nurse-minutes 15`,
`--screener-minutes 10`, `--medical-officer-minutes 5`, and
`--yield 9/10` (an exact fraction, so `--yield 0.92` is 23/25).
The payload also reports required staff for full station capacity
(here 4 nurses, 3 screeners, 2 medical officers) and any staff
shortfall against that, idle session-tail minutes no cycle fits in,
and ratios such as stations per nurse (7/4 here).

## Scenarios

A scenario records added capacity against a plan — extra sessions,
extended minutes on every session, extra chairs/beds, or extra
staff — and is judged by the same arithmetic. One extra session adds
exactly the per-session throughput (96 donations, 432/5 usable) and
closes the gap; the payload also states what sessions alone (1) or
extended minutes alone (45, lifting chairs to 9 slots) would need.
A scenario that still falls short exits `1`; one that changes
nothing, or extends a session past the 960-minute ceiling, is
refused with exit `2` and nothing stored. Plans and scenarios are
immutable: a changed centre is a new plan.

```bash
uv run veinline --db service.db --actor ops-1 capacity scenario CAP-1 --id SCN-1 --extra-sessions 1 --at 2026-12-26T09:00
uv run veinline --db service.db --actor ops-1 capacity scenario CAP-1 --id SCN-2 --extended-minutes 60 --at 2026-12-26T09:00
uv run veinline --db service.db capacity summary CAP-1 # exit 1
```

Extended hours gain less than the raw minutes suggest, because
slots floor per session: +60 minutes gives chairs 9 slots but beds
still 4, for 2120 effective and a gain of 200. Extra chairs can run
into a staff ceiling instead — two more chairs lift stations to
2240 but screeners cap effective capacity at 2160, and the payload
names `screeners` as the bottleneck.

## Summary

`capacity summary` aggregates every recorded plan (optionally one
`--centre`, paged with `--limit`/`--offset`): total demand, total
effective capacity, total shortfall summed over short plans only,
expected usable yield, and the worst-coverage plan. It exits `1`
while any listed plan is short. `capacity summary PLAN-ID` shows one
plan with its recorded scenarios. Both are reads and need no
`--actor`; `plan` and `scenario` are audited mutations.

```bash
uv run veinline --db service.db capacity summary # exit 1
uv run veinline --db service.db --actor ops-1 capacity plan --id CAP-2 --centre "North Centre" --period-days 28 --sessions 20 --session-minutes 360 --chairs 10 --beds 4 --nurses 8 --screeners 3 --medical-officers 2 --demand 1800 --at 2026-12-26T09:00
uv run veinline --db service.db --json capacity summary --centre "North Centre"
```
