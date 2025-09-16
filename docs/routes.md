# Distribution routes

Mobile-session logistics (`logistics`) sends a crew to collect.
Distribution routes are the other direction: one van, loaded at the
depot, dropping units at hospitals and returning. `routes` records
a plan, judges it exactly, and can re-sequence it with
nearest-neighbour construction plus 2-opt improvement.

## Exact grid arithmetic

Delivery points carry grid coordinates in whole metres east/north
of an origin the service chooses (the depot need not be `0,0`).
Distance is Manhattan — `|dx| + |dy|` metres, the city-block
distance a van drives between grid streets — so every distance is
an exact integer. There is no haversine float and no rounded
kilometre anywhere in sequencing, timing, or cost. Travel minutes
are exact fractions (metres over `--speed-metres-per-minute`,
default 500), windows are whole minutes after departure, and cost
is integer minor units: `--fixed-cost-minor` plus
`--cost-per-km-minor` over the exact metres, with the exact
fraction stated in the payload and one rounding, up to the next
minor unit, so a route never bills less than it costs.

A point flag spells the whole drop:

```text
--point id:x_metres:y_metres:demand:window_start:window_end:service_minutes
```

Demand is in the same units as `--capacity-units` (boxes, units —
the service's own load unit, used consistently). The window bounds
service *start*: arriving early waits at the door, arriving after
`window_end` misses the window even if unloading would be quick.

## Feasibility is judged, not assumed

`routes plan` records the planner's own order and evaluates it
whole. Four things can make it infeasible, each with a stable
reason code in the payload, and the full schedule is returned
either way so the planner sees by how much:

- `capacity_exceeded` — total demand over vehicle capacity (a
  single drop over capacity is also named,
  `demand_exceeds_capacity:<id>`, since no ordering fixes it);
- `window_missed:<id>` — service would start after the window;
- `cold_chain_leg_exceeded:<id>` — one leg's travel minutes over
  `--cold-chain-leg-minutes` (default 60), judged per leg: depot
  out, between points, and `cold_chain_leg_exceeded:depot_return`
  for the way home. Each stop states its remaining cold-chain
  budget for that leg, negative when over;
- `shift_exceeded` — back at the depot after `--shift-minutes`
  (default 480).

A feasible plan exits `0`; an infeasible one exits `1` with the
complete payload and is still recorded — the record of a plan that
cannot run is exactly what the next planning round needs.
Malformed input (a point flag with missing fields, an inverted
window, a repeated point id, zero speed) exits `2` and records
nothing. At most 40 points ride one route.

## Optimisation

`routes optimise PLAN --id NEW` rebuilds the recorded request —
same depot, vehicle envelope, and points — and sequences it by
nearest-neighbour (nearest unvisited point from wherever the van
is, point id breaking ties) followed by 2-opt: segment reversals
accepted only when they strictly improve the score, which is
lexicographic — feasibility first, then number of violations, then
distance. A shorter sequence that misses a window the greedy order
met is therefore refused; a route infeasible for an
ordering-independent reason (capacity) still gets shorter. The
scan order is fixed, so the same plan always optimises to the same
sequence. The result is a new plan linked to its source; the
source keeps its order and verdict untouched. The payload compares
input, nearest-neighbour, and optimised distances, the accepted
2-opt moves, and metres/minor units saved against the source.

`routes summary` totals recorded plans — feasible/infeasible and
optimised counts, distance, cost, load, and savings summed over
optimised plans against their sources — exiting `1` while any plan
in scope is infeasible and naming them. `--plan-id` scopes it to
one plan; a scoped optimised plan still reports its saving against
its source.

## Walkthrough

Six drops sequenced in the order they were phoned in drive 64 km;
nearest-neighbour finds 36 km and one 2-opt reversal of its tail
reaches the 32 km optimum:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor planner-1 routes plan --id R-1 --vehicle-id VAN-1 --capacity-units 40 --fixed-cost-minor 2500 --cost-per-km-minor 90 --point A:8000:2000:1:0:480:0 --point B:1000:3000:1:0:480:0 --point C:5000:1000:1:0:480:0 --point D:8000:1000:1:0:480:0 --point E:0:3000:1:0:480:0 --point F:7000:8000:1:0:480:0 --at 2026-12-24T09:30
uv run veinline --db service.db --actor planner-1 routes optimise R-1 --id R-1-OPT --at 2026-12-24T09:30
uv run veinline --db service.db routes summary
uv run veinline --db service.db --json routes summary --plan-id R-1-OPT
uv run veinline --db service.db --actor planner-1 routes plan --id R-BAD --vehicle-id VAN-1 --capacity-units 10 --cold-chain-leg-minutes 5 --point H-1:4000:0:41:0:7:0 --at 2026-12-24T09:30 # exit 1
uv run veinline --db service.db routes summary # exit 1
```

`plan` and `optimise` are audited mutations requiring `--actor`
(and the operator role when a registry exists); `summary` is a
read. Unknown or duplicate plan ids exit `1` under the house error
contract with a stable code; unusable input exits `2`.
