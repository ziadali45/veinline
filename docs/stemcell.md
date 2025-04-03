# Cord blood / stem cell registry

A cord unit is collected once, processed, and cryopreserved until a
recipient search selects it — possibly years later. The `stemcell`
commands bank units with their collection facts, HLA typing, cell
counts, ABO/Rh group, and cryostorage tank position, then search the
bank for a recipient, hold a chosen unit, release the hold, or
discard a unit for a recorded reason. Every mutation needs `--actor`
and writes an audit row in the same transaction.

## Banking a unit

HLA typing covers the A, B, and DRB1 loci, two alleles each, written
as comma-separated pairs (`02:01,03:01`); full spellings
(`A*02:01,A*03:01`, `DRB1*04:01,DRB1*15:01`) are accepted and stored
canonically. The allele panel is closed: an allele the registry does
not list is refused (`unknown_hla_allele`, exit 2), never truncated
to a broader specificity. Cell counts are whole cells: `--tnc` is the
total nucleated cell count and `--cd34` the CD34+ count, which cannot
exceed the total. A cryopreserved unit (the default
`--processing-status`) must name its `--cryo-tank` and
`--cryo-position`, and that position must be free; `collected`,
`volume_reduced`, and `quarantined` units have no tank position yet
and are never offered by a search.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor tech-1 stemcell unit-add --id CB-1 --collection-site "City Maternity" --collected-at 2026-12-20T08:00 --volume-ml 95 --tnc 1200000000 --cd34 6000000 --hla-a 02:01,03:01 --hla-b 07:02,44:02 --hla-dr 04:01,15:01 --blood-group O+ --cryo-tank TANK-1 --cryo-position A01
uv run veinline --db service.db --actor tech-1 stemcell unit-add --id CB-2 --collection-site "City Maternity" --collected-at 2026-12-21T09:15 --volume-ml 80 --tnc 900000000 --cd34 4200000 --hla-a 02:01,11:01 --hla-b 07:02,44:02 --hla-dr 04:01,15:01 --blood-group A+ --cryo-tank TANK-1 --cryo-position A02
uv run veinline --db service.db stemcell units
uv run veinline --db service.db stemcell units --cryo-tank TANK-1 --status available
```

## Searching for a recipient

A search grades every available cryopreserved unit against the
recipient's typing and doses it against their weight:

- **HLA match grade** — exact allele matches over the six A/B/DRB1
  alleles, counted with multiplicity: a homozygous recipient matched
  by one copy of an allele scores one at that locus, not two. Units
  grade 6/6, 5/6, or 4/6; `--min-match` (default 4) raises the floor,
  and the registry never offers below 4/6.
- **Cell dose** — total nucleated cells and CD34+ cells per kilogram
  of recipient weight, as exact fractions. Both floors must be met:
  25,000,000 TNC/kg and 150,000 CD34/kg. The boundary itself passes;
  one cell below it does not, and no float rounding decides.

ABO/Rh does not decide adequacy — ABO-mismatched cord transplants are
routine — but `--blood-group` narrows the pool to an exact group when
local policy asks. Candidates at or above the match floor are listed
best first (adequate before grade, then TNC and CD34 dose), including
units whose dose falls short, flagged with the refusal codes. When no
unit is adequate the search still prints that payload and exits `1`:
a negative answer, not an error. For an 80 kg recipient neither unit
above carries enough cells, so this search exits `1`:

```bash
uv run veinline --db service.db stemcell search --hla-a 02:01,03:01 --hla-b 07:02,44:02 --hla-dr 04:01,15:01 --weight-kg 20
uv run veinline --db service.db stemcell search --hla-a 02:01,03:01 --hla-b 07:02,44:02 --hla-dr 04:01,15:01 --weight-kg 20 --min-match 6
uv run veinline --db service.db stemcell search --hla-a 02:01,03:01 --hla-b 07:02,44:02 --hla-dr 04:01,15:01 --weight-kg 80 # exit 1
```

## Reservation, release, discard

`reserve` holds a unit for an opaque recipient reference. It repeats
the recipient typing, weight, and match floor and re-checks grade and
dose at hold time, so a unit is never taken out of circulation for a
graft it cannot support (`unit_not_adequate`, exit 1). A reserved
unit leaves the search pool until `release` returns it. `discard`
records one closed reason — `low_cell_count`, `insufficient_volume`,
`contamination`, `maternal_infectious_marker`, `haemolysis`,
`clotted`, `hla_typing_failure`, `consent_withdrawn`,
`storage_failure`, or `other` (which needs the detail in `--notes`) —
and a reserved unit must be released before it can be discarded.

```bash
uv run veinline --db service.db --actor coord-1 stemcell reserve CB-1 --recipient R-1 --hla-a 02:01,03:01 --hla-b 07:02,44:02 --hla-dr 04:01,15:01 --weight-kg 20 --at 2026-12-24T10:00
uv run veinline --db service.db stemcell units --status reserved
uv run veinline --db service.db --actor coord-1 stemcell release CB-1 --notes "transplant postponed" --at 2026-12-24T12:00
uv run veinline --db service.db --actor tech-1 stemcell discard CB-2 --reason contamination --notes "positive sterility culture" --at 2026-12-24T13:00
uv run veinline --db service.db stemcell units --status discarded
```

Add `--json` to any command for the machine-readable form: search
matches carry the grade by locus, both doses as exact fractions with
decimals, and the refusal codes for every inadequate candidate.
