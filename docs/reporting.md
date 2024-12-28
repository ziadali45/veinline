# Operational reporting and demand forecasting

The `report` commands are read-only: they need no `--actor`, write no
audit rows, and never change stock. Rates and forecasts are exact
fractions (`5/2` units a day, wastage `1/3`), in text and in JSON
(`{"fraction": "5/2", "numerator": 5, "denominator": 2}`); add the
global `--json` flag for machine-readable output. Periods are
inclusive calendar dates over stored UTC timestamps.

Set up one donor, one collection session, one donation, and a stock
target to report against:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 session add --id S-1 --site "North Hall" --date 2026-12-20 --starts-at 2026-12-20T09:00 --ends-at 2026-12-20T17:00 --capacity 40 --lead nurse-1
uv run veinline --db service.db --actor nurse-1 session open S-1
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30 --session S-1
uv run veinline --db service.db --actor tech-1 inventory target-set --component-type red_cells --blood-group O- --target-units 2
```

## Collections, issues, and wastage

`collections` groups donations by period (`--by day`, `week`, or
`month`), collection site (donations without a session report as
`(no session)`), and donation type, with distinct donors and volume.
It also prints a collection-vs-demand balance by blood group:
donations collected against units issued in the same period. One
donation yields several units, so that ratio is a supply-pressure
indicator, not a yield.

`issues` groups issued units by hospital, component type, and blood
group. `wastage` compares, per component/group cell, units issued
against units that expired or were discarded in the period; the
wastage rate is `(expired + discarded) / (issued + expired +
discarded)`, so it always lies between 0 and 1. Expiry and discard
timing comes from the audit trail, the record of when a unit left
stock; a unit counts once per outcome.

```bash
uv run veinline --db service.db report collections --from 2026-12-01 --to 2026-12-31
uv run veinline --db service.db report collections --from 2026-12-01 --to 2026-12-31 --by month
uv run veinline --db service.db report issues --from 2026-12-01 --to 2026-12-31
uv run veinline --db service.db report wastage --from 2026-12-01 --to 2026-12-31
```

## Retention and turnaround

`retention` reports how many donors have ever donated up to
`--as-of`, what share of them are repeat donors (two or more
donations), and which donors are lapsed: no donation for at least
`--lapsed-days` days (default 365), longest-lapsed first, capped by
`--limit` while `lapsed_count` keeps the full total.

`turnaround` measures donation-to-release time for donations
released in the period, from collection to the first release audit
record: count, exact median and mean, and fastest/slowest, in
seconds with the median also in hours.

```bash
uv run veinline --db service.db report retention --as-of 2026-12-31 --lapsed-days 365
uv run veinline --db service.db report turnaround --from 2026-12-01 --to 2026-12-31
```

## Cover and forecasting

Demand is daily issued units per component/group cell over complete
past days (`--history-days`, default 28, ending yesterday so today's
partial demand cannot skew the forecast), zero-filled where nothing
was issued. Two methods turn that series into a next-day forecast:

- `moving_average` (default): the mean of the last `--window` days
  (default 7; a shorter history uses all of it).
- `exponential`: simple exponential smoothing with weight `--alpha`
  (default `3/10`, given as an exact fraction) on the newest day,
  seeded at the first day of the history.

`cover` lists every managed cell — targeted, stocked, or recently
issued — with available units (issuable: `available` and not past
expiry), its target, the exact daily forecast, whole units needed
over `--horizon-days` (default 7, the ceiling of exact demand),
exact days of cover (`unbounded` at zero demand), and a reorder
suggestion: enough to reach the higher of the target and forecast
demand over `--lead-days` plus `--cover-days` (defaults 2 and 5).
`forecast` prints the same cells; with `--component-type` and
`--blood-group` it focuses on one cell and adds its daily demand
series.

Both exit `1`, payload still printed, when any shown cell is below
target or its horizon demand exceeds the shelf — here the red-cell
target of 2 has nothing on the shelf yet:

```bash
uv run veinline --db service.db report cover --now 2026-12-24T09:30 --history-days 7 # exit 1
uv run veinline --db service.db report forecast --now 2026-12-24T09:30 --history-days 7 --component-type red_cells --blood-group O- # exit 1
uv run veinline --db service.db report forecast --now 2026-12-24T09:30 --method exponential --alpha 1/2 --history-days 7 --component-type red_cells --blood-group O- # exit 1
```

An unusable period (end before start), an unknown method, or a
malformed `--alpha` exits `2` with a stable error code, like every
other command.
