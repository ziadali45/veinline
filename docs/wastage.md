# Blood wastage management

Wastage is managed by root cause, not just totalled. Every lost
unit gets one wastage event naming why it was lost, where, and what
it cost to replace; rates, target bands, Pareto ranking, and
expiry-risk forecasting all read from those events. This sits
beside `report wastage`, which counts expired/discarded units from
the audit trail: the report says how much, this area says why.

## Reasons

| Reason | Category | Avoidable |
| ------ | -------- | --------- |
| `expired` | expiry | yes |
| `outdated_stock` | expiry | yes |
| `temperature_excursion` | cold_chain | yes |
| `transport_failure` | cold_chain | yes |
| `broken` | handling | yes |
| `clinical_discard` | clinical | no |
| `reactive_test` | quality | no |
| `quality_failure` | quality | no |
| `labelling_error` | administrative | yes |
| `other` | administrative | yes, notes required |

`expired` reached its expiry unused. `outdated_stock` is younger
than expiry but too old for the clinical use it was held for — a
stock-rotation failure. `clinical_discard` was sent out in good
faith and discarded by the clinical team. Reactive and quality
failures are the testing system doing its job, so they are not
counted avoidable; `other` counts avoidable until explained, so an
unexplained loss never flatters the avoidable share.

## Recording

`wastage record` moves a live unit out of stock (discarded, or
expired for an expiry loss at or after its expiry) in the same
transaction as the event and its audit rows. Site defaults to the
unit's shelf location; replacement cost defaults by component
(whole blood 120.00, red cells 150.00, plasma 90.00, platelets
350.00, cryoprecipitate 60.00) and can be stated in minor units
with `--unit-cost-minor`. A unit already discarded or expired
through the older paths may still gain its event afterwards, so
historical losses can enter root-cause analysis; an issued,
pooled, or split unit was not wasted here and is refused. One
event per unit, ever.

## Rates and target bands

A wastage rate is the exact fraction of resolved units wasted —
wasted over wasted plus issued in the same scope and period — so
`1/10` means one in ten resolved units was lost. No resolved units
means rate `null`, never zero. `wastage summary` breaks the rate
down by component, blood group, site, and calendar month. Site for
an issued unit is its last recorded placement before issue; units
never placed fall under `(unplaced)`.

Each component has a warning line and a ceiling: red cells and
whole blood warn above 3/100 and breach above 1/20, platelets warn
above 2/25 and breach above 3/25 (seven-day life, unpredictable
demand), plasma and cryoprecipitate warn above 1/100 and breach
above 1/50 (a year of shelf life should almost never waste).
Summary exits `1` with the full payload when any component
breaches, naming the exact excess; warnings are reported but exit
`0`. `--component-type` and `--blood-group` narrow every breakdown.

## Pareto and cost

`wastage pareto` ranks reasons by units wasted with exact unit and
cost shares and a running cumulative share. The vital few are the
smallest ranked prefix reaching 4/5 of all wastage — the causes a
corrective programme attacks first. Cost is integer minor units
throughout, summed exactly; the summary also states the avoidable
share and the mean cost per wasted unit as exact fractions.

## Expiry risk

`wastage expiry-risk` looks at shelf stock (quarantined, available,
reserved, return quarantine) expiring inside `--horizon-days` and
judges it FEFO against forecast daily demand: the moving average
of issued units over complete past days (`--history-days`, default
28), per component/group cell. The k-th unit in expiry order is
reachable only if expected demand before its own expiry reaches k,
so expected waste is the largest exact shortfall over every prefix
— half a unit of expected waste is stated as `1/2`, not rounded.
Already-expired units still on the shelf are certain waste. A cell
is `watch` when any waste is expected and `high` when expected
waste exceeds a quarter of the expiring stock or anything is
already expired; any flagged cell exits `1` with the payload.

## Walkthrough

One red-cell unit is broken at the fridge; with nothing issued the
red-cell rate is `1`, far over its `1/20` ceiling, so summary exits
`1`. The plasma unit is still on the shelf a year later with no
demand history behind it, so expiry-risk flags it:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 inventory location-add --id FRIDGE-1 --name "Red cell fridge" --kind refrigerator --temp-min 2 --temp-max 6 --capacity 200
uv run veinline --db service.db --actor tech-1 wastage record DON-1-RC1 --id W-1 --reason broken --location FRIDGE-1 --at 2026-12-21T09:00 --notes "dropped on transfer"
uv run veinline --db service.db wastage summary --from 2026-12-01 --to 2026-12-31 # exit 1
uv run veinline --db service.db wastage pareto --from 2026-12-01 --to 2026-12-31
uv run veinline --db service.db wastage expiry-risk --at 2026-12-24T09:30 --horizon-days 7
uv run veinline --db service.db wastage expiry-risk --at 2027-12-15T09:30 --horizon-days 7 # exit 1
```
