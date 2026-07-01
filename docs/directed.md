# Directed donations

`directed` records a named donor giving for a named patient. The
donor must meet every allogeneic criterion: a family member who
would be deferred for a stranger is deferred for their relative too,
because the infection risk travels with the unit, not the intention.
`record` derives eligibility from the donor record — a permanent
deferral, or a temporary one still running on the donation date,
refuses the donation with `donor_not_eligible`.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 directed request DR-1 --ref PAT-9 --patient-group A+ --component-type red_cells --units 2 --needed-by 2027-01-15 --at 2027-01-01T09:00
uv run veinline --db service.db --actor nurse-1 directed record DD-1 --request DR-1 --donor D-1 --donor-group O- --relationship sibling --donated-on 2027-01-10 --at 2027-01-10T09:00
uv run veinline --db service.db directed standing DR-1 # exit 1
```

## Irradiation is not optional

Transfusion-associated graft-versus-host disease is the directed
donation risk: a related donor may share HLA haplotypes with the
patient, so every directed cellular component (whole blood, red
cells, platelets) is irradiated. The assessment names
`irradiation_required` on every record, and an unirradiated directed
cellular unit is refused at issue with
`directed_irradiation_required`. Plasma and cryoprecipitate carry no
viable lymphocytes and need no irradiation.

## Confidential exclusion

The donor interview is private and a confidential unit exclusion is
always offered, so a donor who cannot safely say no in front of
family can still keep their unit out of the patient.
`--confidential-exclusion` records the flag; the assessment answers
the operator with `confidential_unit_exclusion` and exit `1`, and
the audit detail never names it.

## No release to general inventory

A directed unit is reserved for its patient and reviewed for discard
seven days after the needed-by date. It is never released to general
inventory: releasing it would break the promise it was collected
under. `standing` re-judges every recorded donation live and exits
`1` while usable units fall short of the request.
