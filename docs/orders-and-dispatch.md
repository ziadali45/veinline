# Hospital orders, allocation, issue, transport, and returns

Hospitals order components for patients identified only by the
hospital's own opaque patient reference — the service never stores
patient names. An order has one or more lines
(`component:group:patient_ref:quantity`, with optional
`:antigen=K`, `:irradiated`, `:washed`, `:screen-negative`, and
`:group-confirmed` tokens). Allocation reserves available units
exact-group first, then compatible substitutes, first-expiry-first-out
within each tier; substitutes are recorded on the allocation, and a
shortage is reported as a partial answer (exit `1`), never silently
short-shipped. Reservations lapse after 4 hours (emergency), 24 hours
(urgent), or 72 hours (routine) unless issued.

The full path below starts from a released red-cell unit. The nine
panel results are what make the donation — and then the unit —
releasable (see `testing-and-release.md`):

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
uv run veinline --db service.db component list --status available
```

Releasing the donation makes its derived units available stock.

## Ordering, allocation, and crossmatch

Only an active hospital may order; `hospital status H-1 suspended`
pauses ordering without erasing history. Red cells and whole blood
need a compatible crossmatch (serological, or electronic when the
line carries `:screen-negative:group-confirmed`) inside its 72-hour
sample window before issue. An incompatible crossmatch releases the
reservation back to stock automatically.

```bash
uv run veinline --db service.db --actor nurse-1 hospital add --id H-1 --name "North General" --contact lab@north
uv run veinline --db service.db --actor nurse-1 order place --id ORD-1 --hospital H-1 --urgency urgent --placed-at 2026-12-24T09:00 --required-by 2026-12-24T21:00 --placed-by lab-north --line red_cells:A+:PAT-77:1
uv run veinline --db service.db --actor tech-1 order allocate ORD-1 --at 2026-12-24T11:00
uv run veinline --db service.db order allocations --order ORD-1
uv run veinline --db service.db --actor tech-1 order crossmatch AL-ORD-1-L1-1 --result compatible --performed-at 2026-12-24T11:30 --performed-by tech-1
uv run veinline --db service.db order show ORD-1
```

Antigen-negative requirements (`:antigen=K`) only match units with a
recorded negative typing: `order antigen DON-1-RC1 --antigen K
--result negative --tested-by tech-1`. `order release` frees one
reservation with a reason; `order expire-reservations` sweeps lapsed
ones and exits `1` when any lapsed. Cancelling an order releases its
reservations; once anything is issued, cancellation is refused.

## Issue, transport, and delivery

Issue is atomic: every unit on the note passes reservation,
crossmatch, and shelf-life checks or none move. Shipments pack issued
units into a validated transport box, track custody handovers, and
require temperature logging before delivery can be confirmed. An
excursion on arrival quarantines the units and exits `1`.

```bash
uv run veinline --db service.db --actor tech-1 dispatch issue ORD-1 --id ISS-1 --at 2026-12-24T12:00
uv run veinline --db service.db --actor tech-1 inventory location-add --id BOX-1 --name "Transport box 1" --kind transport_box --temp-min 2 --temp-max 6 --capacity 10
uv run veinline --db service.db --actor tech-1 dispatch shipment-pack ISS-1 --box BOX-1 --id SHP-1 --at 2026-12-24T12:15
uv run veinline --db service.db --actor tech-1 dispatch shipment-dispatch SHP-1 --handed-to courier-7 --at 2026-12-24T12:30
uv run veinline --db service.db --actor courier-7 dispatch shipment-temperature SHP-1 --celsius 4.5 --at 2026-12-24T13:00
uv run veinline --db service.db --actor courier-7 dispatch shipment-deliver SHP-1 --received-by lab-north --at 2026-12-24T13:30
uv run veinline --db service.db dispatch shipment-show SHP-1
```

When the last issued unit of an order is delivered, the order
completes. Partial issue is explicit: `dispatch issue ORD-1
--allocation AL-...` issues a subset and the order shows
`partially_issued` until the rest follow.

## Returns

A returned unit always lands in return quarantine. It re-enters stock
only when the seal is intact, the temperature record stayed in band,
it came back inside its window (72 hours for red cells and whole
blood, 24 hours for plasma, platelets, and cryoprecipitate), and more
than 24 hours of shelf life remains. A refused return exits `1` and
can only be discarded.

```bash
uv run veinline --db service.db --actor tech-1 dispatch return-record DON-1-RC1 --seal-intact --min-celsius 3 --max-celsius 5 --id RET-1 --at 2026-12-24T17:00
uv run veinline --db service.db --actor tech-1 inventory location-add --id FRIDGE-1 --name "Main fridge" --kind refrigerator --capacity 40
uv run veinline --db service.db --actor tech-1 dispatch return-release RET-1 --location FRIDGE-1 --at 2026-12-24T17:30
uv run veinline --db service.db dispatch returns --hospital H-1
```
