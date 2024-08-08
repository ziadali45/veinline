# Component preparation

Components are derived from a collected donation within 24 hours of
collection. Yields are explicit (`component_type:volume_ml`,
repeatable) and must conserve volume: the sum of yields plus recorded
loss cannot exceed the donation volume. Unit ids are deterministic —
`DON-1-RC1`, `DON-1-PLS1`, `DON-1-PLT1` — so labels are stable.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db component show DON-1-RC1
uv run veinline --db service.db component list --status quarantined
uv run veinline --db service.db component trace DON-1-RC1
uv run veinline --db service.db component summary
```

Derived units start `quarantined`. A unit can be released only when
every source donation is released through the laboratory panel (see
`testing-and-release.md`); pooled units check all parents.

## Processing

Processing never extends expiry beyond the safety cap for the action:
irradiation caps red cells at 28 days from collection, washing gives
24 hours, freezing must happen inside its window, thawed plasma gets
5 days and thawed cryoprecipitate 6 hours.

```bash
uv run veinline --db service.db --actor tech-1 component process DON-1-RC1 --action irradiate --at 2026-12-21T09:00
uv run veinline --db service.db --actor tech-1 component split DON-1-PLS1 --at 2026-12-21T09:30 --volumes 110,105
uv run veinline --db service.db component list
```

Splitting conserves volume with a fixed 5 ml process loss; the parent is consumed and the
aliquots (`-S1`, `-S2`, …) inherit its expiry and lineage. Pooling
combines 4–6 buffy-coat platelet units of one blood group into a
single pooled unit whose id is derived from its parents, and
`component cryo` makes cryoprecipitate from frozen plasma.

## Discard and expiry

```bash
uv run veinline --db service.db --actor tech-1 component discard DON-1-PLS1-S2 --reason bag_damage --notes "leaking seal"
uv run veinline --db service.db component summary
```

Discard requires a reason code; `other` also requires `--notes`.
Units past expiry are marked with `component expire` (or the
inventory sweep) — expiry is a recorded transition, never a silent
deletion, so traceability survives it.
