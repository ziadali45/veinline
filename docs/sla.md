# Hospital service level agreements: targets, measurement, credits

An SLA is the service promise attached to a hospital's billing
contract. It states how fast an order of each urgency must be
completely issued (whole minutes per urgency: emergency, urgent,
routine), what fraction of requested units must be filled, and what
fraction of orders must complete inside their delivery window.
Rates are exact fractions and money is integer minor units, so a
breach verdict and its service credit reproduce to the unit and
the penny.

A definition hangs off an active contract belonging to the same
hospital and must run inside that contract's dates; one hospital
holds one SLA at a time, so overlapping promises are refused.
Delivery windows must not shrink as urgency falls.

The walkthrough issues one red-cell unit on an emergency order
three hours after placement, inside a four-hour emergency window,
so December measures compliant.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group A+ --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 test record DON-1 --code abo_rh_confirmation --stage initial --result negative --confirmed-group A+ --performed-at 2026-12-20T12:00
uv run veinline --db service.db --actor tech-1 test record DON-1 --code antibody_screen --stage initial --result negative --performed-at 2026-12-20T12:01
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_antigen_antibody --stage initial --result negative --performed-at 2026-12-20T12:02
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-20T12:03
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_surface_antigen --stage initial --result negative --performed-at 2026-12-20T12:04
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_nat --stage initial --result negative --performed-at 2026-12-20T12:05
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_antibody --stage initial --result negative --performed-at 2026-12-20T12:06
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_nat --stage initial --result negative --performed-at 2026-12-20T12:07
uv run veinline --db service.db --actor tech-1 test record DON-1 --code syphilis --stage initial --result negative --performed-at 2026-12-20T12:08
uv run veinline --db service.db --actor tech-1 test release DON-1
uv run veinline --db service.db --actor nurse-1 hospital add --id H-1 --name "North General" --contact lab@north
uv run veinline --db service.db --actor nurse-1 billing price-list-add --id PL-1 --effective-from 2026-12-01 --price red_cells:18250
uv run veinline --db service.db --actor nurse-1 billing contract-add --id CON-1 --hospital H-1 --price-list PL-1 --starts-on 2026-12-01
uv run veinline --db service.db --actor nurse-1 sla define --id SLA-1 --hospital H-1 --contract CON-1 --effective-from 2026-12-01 --effective-to 2026-12-31 --emergency-minutes 240 --urgent-minutes 1440 --routine-minutes 4320 --fill-rate-target 95 --on-time-target 90 --monthly-fee-minor 100000
uv run veinline --db service.db --actor nurse-1 order place --id ORD-1 --hospital H-1 --urgency emergency --placed-at 2026-12-24T09:00 --required-by 2026-12-24T21:00 --placed-by lab-north --line red_cells:A+:PAT-77:1
uv run veinline --db service.db --actor tech-1 order allocate ORD-1 --at 2026-12-24T11:00
uv run veinline --db service.db --actor tech-1 order crossmatch AL-ORD-1-L1-1 --result compatible --performed-at 2026-12-24T11:30 --performed-by tech-1
uv run veinline --db service.db --actor tech-1 dispatch issue ORD-1 --id ISS-1 --at 2026-12-24T12:00
uv run veinline --db service.db --actor nurse-1 sla measure --id M-1 --sla SLA-1 --period-start 2026-12-01 --period-end 2026-12-31 --measured-at 2027-01-02T09:00
uv run veinline --db service.db sla scorecard --hospital H-1 --month 2026-12
```

## How a period is measured

Measurement derives from the real order and issue records, never
hand-entered counts. Non-cancelled orders placed in the period
count; fill rate is distinct units issued before the period closed
over units requested, and an order completes at the issue that
first filled it, so a replacement after a return neither overfills
the rate nor rewrites the delivery time. On-time rate counts
orders completed inside their urgency window over orders whose
verdict is known: completed orders plus unfilled orders whose
deadline passed by period end. An unfilled order still inside its
window is pending, neither credited nor blamed. Any late emergency
order breaches on its own (`emergency_delivery_breach`), however
good the blended rates look; the other breach kinds are
`fill_rate_breach` and `on_time_breach`. A period with no orders
measures `no_activity` with null rates, not a silent pass.

Each breach kind earns its percent of the monthly fee as a service
credit (defaults: fill 5%, on-time 5%, emergency 10%), rounded
half up once per kind in minor units and bounded by the credit cap
percent (default 25%). A breached measurement is recorded in full
and exits `1`; measuring an open period, a period outside the
agreement, or the same period twice is refused.

A second hospital whose emergency order is never filled breaches
all three kinds and earns 20% of its fee:

```bash
uv run veinline --db service.db --actor nurse-1 hospital add --id H-2 --name "South General"
uv run veinline --db service.db --actor nurse-1 billing contract-add --id CON-2 --hospital H-2 --price-list PL-1 --starts-on 2026-12-01
uv run veinline --db service.db --actor nurse-1 sla define --id SLA-2 --hospital H-2 --contract CON-2 --effective-from 2026-12-01 --effective-to 2026-12-31 --emergency-minutes 240 --urgent-minutes 1440 --routine-minutes 4320 --fill-rate-target 95 --on-time-target 90 --monthly-fee-minor 100000
uv run veinline --db service.db --actor nurse-1 order place --id ORD-2 --hospital H-2 --urgency emergency --placed-at 2026-12-24T09:00 --required-by 2026-12-24T21:00 --placed-by lab-south --line red_cells:A+:PAT-88:2
uv run veinline --db service.db --actor nurse-1 sla measure --id M-2 --sla SLA-2 --period-start 2026-12-01 --period-end 2026-12-31 --measured-at 2027-01-02T09:00 # exit 1
uv run veinline --db service.db sla scorecard --hospital H-2 --month 2026-12 # exit 1
```

## Monthly scorecard

`sla scorecard --hospital H --month YYYY-MM` judges every agreement
the hospital held that month together: exact rates against targets,
breach codes, and total service credit. An agreement that started
or ended mid-month is judged on the clipped period it covered; one
with no measurement for that period stands as `measurement_missing`,
never silently compliant. The scorecard exits `1` while any entry
is breached, unmeasured, or saw no activity.

## Chasing orders before they breach

`sla at-risk --hospital H --at MOMENT --within-minutes N` lists
incomplete orders whose deadline falls inside the horizon, soonest
first, with exact minutes to the deadline (negative once overdue)
and units remaining. Completed orders never appear, however late
they were, and units issued after the as-of moment do not rescue
an order retrospectively. It exits `1` while the chase list is
non-empty. For the second hospital above, two hours after its
emergency order was placed the deadline is two hours away; the
first hospital's order, issued at noon, no longer appears:

```bash
uv run veinline --db service.db sla at-risk --hospital H-2 --at 2026-12-24T11:00 --within-minutes 180 # exit 1
uv run veinline --db service.db sla at-risk --hospital H-1 --at 2026-12-24T12:30 --within-minutes 180
```
