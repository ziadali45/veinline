# Inventory and storage

Storage locations have a kind (refrigerator, freezer, platelet
incubator, quarantine store, room store, transport box), a
temperature band, and a capacity. Units are placed and moved between
locations with a full movement history; stock views are
first-expiry-first-out (FEFO).

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor tech-1 inventory location-add --id FRIDGE-1 --name "Red cell fridge" --kind refrigerator --temp-min 2 --temp-max 6 --capacity 200
uv run veinline --db service.db inventory location-list
uv run veinline --db service.db inventory location-show FRIDGE-1
uv run veinline --db service.db inventory stock
uv run veinline --db service.db inventory units FRIDGE-1
```

`inventory stock` is the zero-filled grid of available, quarantined,
and expired-awaiting-sweep counts per component type and blood
group. `inventory fefo` lists issuable units earliest-expiry first
and exits `1` when nothing matches; `inventory expiring` lists units
expiring inside a window, and `inventory sweep` records the expiry
transition for units past their expiry instant.

## Targets and shortages

```bash
uv run veinline --db service.db --actor tech-1 inventory target-set --component-type red_cells --blood-group O- --target-units 10
uv run veinline --db service.db inventory targets
uv run veinline --db service.db inventory shortages # exit 1
```

`shortages` compares available stock with targets and exits `1` on
any shortage, so it can drive an alert script directly.

## Temperature

```bash
uv run veinline --db service.db --actor tech-1 inventory temperature-record FRIDGE-1 --celsius 4.2 --at 2026-12-20T08:00
uv run veinline --db service.db --actor tech-1 inventory temperature-record FRIDGE-1 --celsius 9.5 --at 2026-12-20T09:00
uv run veinline --db service.db --actor tech-1 inventory temperature-record FRIDGE-1 --celsius 4.0 --at 2026-12-20T10:00
uv run veinline --db service.db inventory temperature-list FRIDGE-1
uv run veinline --db service.db inventory excursions FRIDGE-1 # exit 1
```

An excursion is a run of out-of-band readings; `excursions` exits
`1` when any are found. `inventory flag-excursion` holds the
available units that were present in the location during an
excursion so they cannot be issued until reviewed. Placement and
movement (`inventory place`, `inventory move`, `inventory history`)
record actor, time, and reason for every unit movement.
