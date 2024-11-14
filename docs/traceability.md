# Recipients, transfusion records, and vein-to-vein traceability

Traceability closes the chain: every issued unit can be followed back
to its donation and donor, and forward to the recipient who received
it. Recipients are opaque references only — the hospital's own
patient identifier, never a name — registered with their blood group
and antibody history (a flag plus known specificities such as `K`,
which imply the flag). A transfusion record names only the unit, the
recipient, when, the outcome, and the volume; hospital, order, issue,
and allocation are derived from the issue paperwork, so the record
cannot claim a chain the paperwork does not support.

The path below builds one issued red-cell unit and one issued plasma
unit for the same patient (see `orders-and-dispatch.md` for the
ordering steps in detail):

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
uv run veinline --db service.db --actor nurse-1 order place --id ORD-1 --hospital H-1 --urgency urgent --placed-at 2026-12-24T09:00 --required-by 2026-12-24T21:00 --placed-by lab-north --line red_cells:A+:PAT-77:1 --line plasma:A+:PAT-77:1
uv run veinline --db service.db --actor tech-1 order allocate ORD-1 --at 2026-12-24T11:00
uv run veinline --db service.db --actor tech-1 order crossmatch AL-ORD-1-L1-1 --result compatible --performed-at 2026-12-24T11:30 --performed-by tech-1
uv run veinline --db service.db --actor tech-1 dispatch issue ORD-1 --id ISS-1 --at 2026-12-24T12:00
```

## Registering the recipient and recording transfusions

Register the recipient reference before recording against it.
Recording is refused (exit `1`) when the unit was never issued, was
already transfused, would predate its issue or postdate its expiry,
was issued for a different patient reference, or is
group-incompatible with the registered recipient; a volume larger
than the unit itself is unusable input (exit `2`). Outcomes are
`completed`, `stopped`, and `adverse_suspected`; the latter two
require `--notes` for haemovigilance follow-up and exit `1` — the
record is stored, but the answer is a negative one.

```bash
uv run veinline --db service.db --actor nurse-1 recipient add --ref PAT-77 --blood-group A+ --antibody K --at 2026-12-24T08:00
uv run veinline --db service.db recipient list --antibody-history
uv run veinline --db service.db --actor nurse-1 transfusion record --unit DON-1-RC1 --recipient PAT-77 --transfused-at 2026-12-24T13:00 --volume-ml 250
uv run veinline --db service.db --actor nurse-1 transfusion record --unit DON-1-PL1 --recipient PAT-77 --transfused-at 2026-12-24T14:00 --volume-ml 60 --outcome adverse_suspected --notes "febrile reaction, sample sent to laboratory" # exit 1
uv run veinline --db service.db transfusion list --recipient PAT-77
uv run veinline --db service.db recipient show PAT-77
```

## Tracing in both directions

`trace unit` assembles the whole chain for one unit — donor,
donation, sibling components from that donation, allocation, issue,
hospital, recipient, and outcome — with absent links shown as `-`
for a unit that has not travelled that far. `trace donor` is the
lookback direction: every unit from every donation by that donor,
with the hospital and recipient each reached, so a later positive
result can find everyone exposed.

```bash
uv run veinline --db service.db trace unit DON-1-RC1
uv run veinline --db service.db trace donor D-1
```

Add `--json` to any of these commands for the same chain as
structured data; unknown units, donors, and recipients exit `1` with
a stable error code such as `unit_not_found`.
