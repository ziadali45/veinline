# Mobile session logistics

A session plan sends one vehicle and its crew to one collection
session. The plan's window covers loading, travel, the session, and
the return leg: planned departure must be no later than the session
start, and planned return no earlier than the session end
(`plan_window_misses_session`). Route stops are recorded in order
inside that window, each with its arrival time.

Vehicles carry a number of transport boxes and crew seats and declare
a refrigeration band. Only an `available` vehicle whose band sits
inside the whole-blood band of 2..6 °C can take a plan
(`vehicle_not_available`, `vehicle_band_unsuitable`); a freezer van
can be registered, but it cannot collect. One box holds ten units,
so the expected yield must fit the box capacity
(`vehicle_over_capacity`), and the expected units of every active
plan for a session together must not exceed the session's donor
capacity (`expected_units_exceed_session`).

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 session add --id S-1 --site "North Hall" --date 2026-12-20 --starts-at 2026-12-20T09:00 --ends-at 2026-12-20T17:00 --capacity 40 --lead lead-1
uv run veinline --db service.db --actor nurse-1 logistics vehicle-add --id VAN-1 --boxes 6 --seats 8 --temp-min 2 --temp-max 6
uv run veinline --db service.db --actor nurse-1 logistics vehicle-add --id VAN-2 --boxes 4 --seats 6 --temp-min 2 --temp-max 6 --status maintenance
uv run veinline --db service.db logistics vehicles
uv run veinline --db service.db --actor nurse-1 logistics plan-add --id PLAN-1 --session S-1 --vehicle VAN-1 --departs-at 2026-12-20T07:30 --returns-at 2026-12-20T18:30 --expected-units 35 --item "blood bags" --item labels --item "temperature logger" --stop Depot@2026-12-20T07:30 --stop "North Hall@2026-12-20T08:15" --stop Depot@2026-12-20T18:30
```

A vehicle cannot serve two overlapping plans
(`vehicle_double_booked`); windows that merely touch do not clash,
so a van back at 18:30 can leave again at 18:30. Crew are actor
names with one role each on a plan — `lead`, `driver`, or
`phlebotomist` — and the same actor cannot crew two overlapping
plans (`crew_double_assigned`) or hold two roles on one plan, which
is what makes the lead and the driver necessarily distinct people.
A plan has at most one lead, and the crew must fit the vehicle's
seats.

## Loading and departure

`checklist` ticks one equipment item as loaded, recording who ticked
it and when; ticking the last outstanding item moves the plan from
`planned` to `loaded`. `check` is the read-only readiness question:
it exits `1` with its payload while the checklist is incomplete, a
lead or driver is missing, or the vehicle is unavailable, and `0`
once the plan can depart. Departing early is refused the same way
(`checklist_incomplete`, `crew_incomplete`).

```bash
uv run veinline --db service.db logistics check PLAN-1 # exit 1
uv run veinline --db service.db --actor nurse-1 logistics assign-crew PLAN-1 lead-1 --role lead
uv run veinline --db service.db --actor nurse-1 logistics assign-crew PLAN-1 driver-1 --role driver
uv run veinline --db service.db --actor nurse-1 logistics assign-crew PLAN-1 phleb-1 --role phlebotomist
uv run veinline --db service.db --actor nurse-1 logistics checklist PLAN-1 "blood bags" --at 2026-12-20T07:00
uv run veinline --db service.db --actor nurse-1 logistics checklist PLAN-1 labels --at 2026-12-20T07:05
uv run veinline --db service.db --actor nurse-1 logistics checklist PLAN-1 "temperature logger" --at 2026-12-20T07:10
uv run veinline --db service.db logistics check PLAN-1
uv run veinline --db service.db --actor nurse-1 logistics depart PLAN-1 --at 2026-12-20T07:30
uv run veinline --db service.db logistics plans --status departed
uv run veinline --db service.db --actor nurse-1 logistics return PLAN-1 --at 2026-12-20T18:30
```

Plans move `planned -> loaded -> departed -> returned`, and a
planned or loaded plan can be cancelled with a reason; departed
plans cannot. Cancelling or returning frees the vehicle and crew
for overlapping work. Every mutation needs the global `--actor` and
is audited in the same transaction; add `--json` before `logistics`
for the machine-readable payload, which carries the crew, checklist,
route stops, boxes needed, outstanding items, and missing roles
alongside the plan itself.
