# Inter-site stock transfers

A site is a storage location holding available stock — a refrigerator,
freezer, or platelet incubator at one centre. Transport boxes and
quarantine stores are transit and segregation, never transfer
endpoints. Each site can carry a stock target per component type and
blood group; `transfer suggest` compares issuable stock at targeted
sites with those targets and proposes exact moves from sites above
target to sites below it. A suggestion never takes a source below its
target or lifts a destination above its target, and it exits `1` with
an empty payload when no pair of sites can rebalance.

The path below starts from one released red-cell unit at the north
site (the nine panel results are what make the donation releasable;
see `testing-and-release.md`):

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 test record DON-1 --code abo_rh_confirmation --stage initial --result negative --confirmed-group O- --performed-at 2026-12-20T12:00
uv run veinline --db service.db --actor tech-1 test record DON-1 --code antibody_screen --stage initial --result negative --performed-at 2026-12-20T12:01
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_antigen_antibody --stage initial --result negative --performed-at 2026-12-20T12:02
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-20T12:03
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_surface_antigen --stage initial --result negative --performed-at 2026-12-20T12:04
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_nat --stage initial --result negative --performed-at 2026-12-20T12:05
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_antibody --stage initial --result negative --performed-at 2026-12-20T12:06
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_nat --stage initial --result negative --performed-at 2026-12-20T12:07
uv run veinline --db service.db --actor tech-1 test record DON-1 --code syphilis --stage initial --result negative --performed-at 2026-12-20T12:08
uv run veinline --db service.db --actor tech-1 test release DON-1
uv run veinline --db service.db --actor tech-1 inventory location-add --id NORTH --name "North fridge" --kind refrigerator --temp-min 2 --temp-max 6 --capacity 50
uv run veinline --db service.db --actor tech-1 inventory location-add --id SOUTH --name "South fridge" --kind refrigerator --temp-min 2 --temp-max 6 --capacity 50
uv run veinline --db service.db --actor tech-1 inventory location-add --id BOX-1 --name "Transport box 1" --kind transport_box --temp-min 2 --temp-max 6 --capacity 10
uv run veinline --db service.db --actor tech-1 inventory location-add --id QUAR-1 --name "South quarantine" --kind quarantine_store --temp-min 2 --temp-max 6 --capacity 10
uv run veinline --db service.db --actor tech-1 inventory place DON-1-RC1 NORTH --reason released --at 2026-12-20T13:00
```

## Targets and suggestions

North holds one O- red-cell unit against a target of zero; south
holds none against a target of one, so exactly one unit should move:

```bash
uv run veinline --db service.db --actor tech-1 transfer target --location NORTH --component-type red_cells --blood-group O- --target-units 0
uv run veinline --db service.db --actor tech-1 transfer target --location SOUTH --component-type red_cells --blood-group O- --target-units 1
uv run veinline --db service.db transfer targets
uv run veinline --db service.db transfer suggest --at 2026-12-24T09:30
```

Only sites with a target for a cell take part in suggestions: without
a target there is no surplus to give or shortage to fill. Add
`--component-type` or `--blood-group` to narrow the proposal.

## Request, pick, dispatch, receive

A transfer is requested for an exact quantity of one component type
and blood group, approved, then picked first-expiry-first-out from the
source site's available units. Picking refuses a partial pick, and a
unit is only eligible if strictly more than `--min-shelf-hours`
(default 72) of shelf life will remain at the expected arrival
(`--arrives-at`, or `--transit-hours` from the pick). Picked units are
reserved where they sit, so they cannot be allocated to a hospital
order in the meantime; cancelling before dispatch releases them back
to the source shelf. Dispatch moves them into a validated transport
box — kind, band, and capacity are checked, as for shipments:

```bash
uv run veinline --db service.db --actor tech-1 transfer request --id TR-1 --from NORTH --to SOUTH --component-type red_cells --blood-group O- --quantity 1 --urgency urgent --at 2026-12-24T09:30
uv run veinline --db service.db --actor lead-1 transfer approve TR-1 --at 2026-12-24T09:45
uv run veinline --db service.db --actor tech-1 transfer pick TR-1 --at 2026-12-24T10:00 --transit-hours 6
uv run veinline --db service.db --actor tech-1 transfer dispatch TR-1 --box BOX-1 --handed-to courier-7 --at 2026-12-24T10:30
uv run veinline --db service.db transfer show TR-1
uv run veinline --db service.db transfer list --status in_transit
```

Receipt reconciles every picked unit to exactly one outcome, named
explicitly: `--received` units become available stock at the
destination site (or an explicit `--into` shelf), `--damaged` units go
to the `--quarantine` store for investigation, and `--short` units
(missing on arrival) are quarantined unplaced until found. A unit in
no list, or in two, refuses the receipt. Only an all-intact receipt
closes as `received`; any damaged or short unit closes the transfer
as `short_received` and exits `1` with the full reconciliation, so the
shortfall is visible to scripts. A unit that expired in transit
cannot be received as usable stock — record it as damaged:

```bash
uv run veinline --db service.db --actor south-tech transfer receive TR-1 --received DON-1-RC1 --at 2026-12-24T16:00
uv run veinline --db service.db transfer show TR-1
uv run veinline --db service.db transfer suggest --at 2026-12-24T16:30 # exit 1
```

After the move both sites sit exactly on target, so there is nothing
left to suggest. `transfer cancel TR-1 --reason "..."` cancels any
transfer that has not been dispatched; once units are in transit they
can only be received and reconciled.
