# Inventory optimisation

Forecasting (`report forecast`, `report cover`) says what demand
will be. Inventory optimisation answers the stocking questions
behind it: how many units of each component/group cell to hold
(the par level), when to reorder, how fresh the shelf actually is,
how much cover substitution really adds, and what a candidate
policy would have done against the demand that already happened.
Every mean, variance, and rate is an exact fraction; the only
rounding is the ceiling to whole shelf units.

## Par levels

`inventory-opt par` records a policy for one cell. Demand history
is issued units per day over complete past days (`--history-days`,
default 28, ending yesterday so today's partial demand never drags
the policy around). From that history, exactly:

- mean and population variance of daily demand (divide by n: the
  history is the whole window the policy is tuned against);
- safety stock for a service level, `ceil(z * sqrt(variance *
  interval))`, computed with integer arithmetic — no float square
  root anywhere. Service levels are the tabulated percents 80, 85,
  90, 95, 97.5, 99, 99.5, 99.9 with their exact z values (95% is
  16449/10000); anything else is refused, never interpolated, so
  asking for 96% means choosing the 95% or 97.5% policy meant;
- the reorder point: mean lead-time demand (`--lead-days`, default
  2) plus lead-time safety stock;
- the order-up-to par level: mean demand plus safety stock over
  the protection interval, lead time plus review period
  (`--review-days`, default 7), because stock ordered at a review
  must last until the next order arrives.

For example, daily demand 2, 4, 4, 6 has mean 4 and variance 2.
At 95% with lead 2 and review 3, lead safety is
`ceil(1.6449 * sqrt(4)) = 4`, so the reorder point is 12;
protection safety over 5 days is 6, so par is 26.

The record is a snapshot: history window, exact mean/variance,
shelf as found (unexpired available units), and whether stock was
below par. Later movement never rewrites it. Below par exits `1`
with the full payload, naming the shortfall; at or above par
exits `0`. The payload also states substitution cover (below).

## Substitution-aware cover

Exact-group cover understates what the shelf can do; total usable
cover can hide that it spends universal stock. The par payload
states both: exact units, compatible substitute units (by the same
compatibility rules allocation uses — red cells and plasma
substitute in opposite directions), incompatible units, exact and
total cover in days at mean demand, the cover gained by
substituting, the substitution share of usable stock, and the
shortfall against par that remains after substitution. O- red
cells have no substitutes, so their cover is exact cover, stated
as such rather than flattered by the A+ shelf beside them.

## Policy simulation

`inventory-opt simulate POLICY --id SIM --shelf-life-days N`
replays a recorded policy against demand history and stores the
run beside the policy. Opening stock and history length default
to the policy snapshot; both can be overridden to ask what-if
questions. Each simulated day, in order: orders due arrive fresh;
batches reaching shelf life expire as wastage; demand is fulfilled
oldest-expiry first (FEFO), the rest unmet; then, on a review day,
if shelf plus pipeline is at or below the reorder point, order up
to par, arriving after the lead time. Nothing is randomised, so
the same history and policy replay identically, day by day, in
the payload trace.

Stored results are exact: fill rate over total demand (`null` at
zero demand, never a flattering 1), wastage rate over resolved
units (fulfilled plus wasted), stockout days and share, orders
placed, and mean closing stock. Any unmet demand exits `1` with
the full payload. A zero-lead-time policy cannot be simulated day
by day and is refused rather than silently given a lead time.

Candidate policies can be ranked against the same history in the
domain layer (`rank_candidates`): highest fill rate first, then
lowest wastage rate, then fewest unmet units, then the smaller
shelf — a stated lexicographic order, never a blended score that
hides the fill-versus-wastage trade-off being chosen.

## Shelf age and freshness

`inventory-opt age` profiles available stock per cell by elapsed
shelf-life fraction, exact buckets with inclusive lower bounds:
`fresh` under a quarter gone, `mid` a quarter to a half, `ageing`
a half to three quarters, `old` three quarters to expiry, and
`expired` at or past expiry. Expired units still in available
status stay in the profile — hiding them would flatter freshness
exactly where it matters — and any expired unit exits `1` naming
the units. Each cell states bucket counts and exact shares, mean
age and remaining life, the oldest unit, and the freshness index:
mean remaining shelf-life share per unit, floored at zero once
expired, so a shelf of half-life units reads exactly `1/2`.

## Walkthrough

A new service has no issued-demand history and no shelf stock, so
par is honestly zero — not a default target invented for it — the
simulation has no demand to fill (fill rate `null`), and the age
profile is empty. As issues accumulate, the same commands derive
the policy from that history instead:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor planner-1 inventory-opt par --id POL-1 --component-type red_cells --blood-group O- --at 2026-12-24T09:30
uv run veinline --db service.db --actor planner-1 inventory-opt simulate POL-1 --id SIM-1 --shelf-life-days 35 --at 2026-12-24T09:30
uv run veinline --db service.db inventory-opt age --at 2026-12-24T09:30
uv run veinline --db service.db --json inventory-opt age --component-type red_cells --blood-group O-
```

`par` and `simulate` are audited mutations requiring `--actor`
(and the operator role when a registry exists); `age` is a read.
Unusable input — an untabulated service level, a negative opening
stock, an unknown policy — exits `2` or, for unknown identifiers
and duplicate ids, `1` under the house error contract, always
with a stable error code and never a silently clamped value.
