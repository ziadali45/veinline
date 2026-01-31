# Component QC: specification sampling and monthly standing

Laboratory QC watches the analyser; component QC watches the
product. A sample of finished units is measured for the parameters
that define each component, every measurement is judged against an
exact specification limit, and the month is judged as a process:
what fraction of sampled units met each limit, against a 75% or
90% criterion, and how capable the process is of staying inside
the limits.

## Specification limits

Limits are exact fractions of the decimal values recorded, and
each measurement snapshots the limits it was judged against, so a
later policy revision never re-judges history. The panel is closed
per component — a missing, duplicated, or un-sampled parameter is
refused, never filed as a partial pass.

| Component | Parameter | Limit | Criterion |
| --- | --- | --- | --- |
| whole_blood | volume_ml | 405–495 | 90% |
| whole_blood | haemoglobin_g | ≥ 45 | 90% |
| whole_blood | haematocrit | 0.35–0.45 | 75% |
| red_cells | volume_ml | 220–340 | 75% |
| red_cells | haemoglobin_g | ≥ 40 | 90% |
| red_cells | haematocrit | 0.50–0.70 | 90% |
| plasma | volume_ml | 200–350 | 75% |
| plasma | platelet_count_1e9 | ≤ 15 | 75% |
| platelets | volume_ml | 150–400 | 75% |
| platelets | platelet_count_1e9 | ≥ 240 | 90% |
| platelets | ph | 6.4–7.4 | 90% |
| cryoprecipitate | volume_ml | 10–20 | 75% |
| all | leucocyte_count_1e6 | < 1 (strict) | 90% |

Counts are per unit: platelet dose in ×10⁹/unit, residual
leucocytes in ×10⁶/unit for leucodepleted components. Haematocrit
is a fraction, so `haematocrit=60` is refused as implausible
rather than read as sixty percent. A value exactly on an inclusive
bound passes; leucocytes at exactly 1 fail the strict bound.

## Sampling a unit

The component type is read from the unit itself, never restated.
A unit is sampled once — the measurement is destructive or consumes
the segment — and issued, pooled, or split units are refused
because their material is not here to sample. Discarded and
expired units can be sampled: end-of-shelf-life QC is where pH
evidence comes from. A failed sample records its verdict and
exits 1 with the full payload; it is evidence, not an error.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation assess D-1 --id A-1 --on 2026-12-20 --haemoglobin 140
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 component-qc sample --id QC-1 --unit DON-1-RC1 --sampled-at 2026-12-24T10:00 --measure volume_ml=280 --measure haemoglobin_g=52 --measure haematocrit=0.60 --measure leucocyte_count_1e6=0.3
uv run veinline --db service.db --actor tech-1 component-qc sample --id QC-2 --unit DON-1-PLS1 --sampled-at 2026-12-24T10:30 --measure volume_ml=220 --measure platelet_count_1e9=8 --measure leucocyte_count_1e6=0.2
uv run veinline --db service.db component-qc summary --month 2026-12
```

## The monthly standing

The sampling rule is the classic one: sample 1% of production or
four units a month, whichever is greater, capped at production
itself — a month that made two units cannot sample four, and a
month that made none requires none. Production is counted from
the component register (units created in the month); sampled
units belong to the month they were measured in. Oversampling is
reported, never trimmed.

Per parameter the summary gives the exact pass rate as a fraction
against its criterion (exactly 9/10 meets 90%, exactly 3/4 meets
75%), the exact mean and sample variance, and the capability
indices Cp = (upper − lower)/6s and Cpk = min((upper − mean)/3s,
(mean − lower)/3s) over whichever limits exist. Cp is undefined
for one-sided specifications, and both indices are undefined with
fewer than two values or zero variance — identical readings prove
the gauge, not the process. The square root in s makes Cp/Cpk the
one documented approximation; every input stays exact. Cpk at or
above 4/3 is capable, 1 to 4/3 marginal, below 1 incapable.

`summary` exits 1 while any component's sampling fell short of
the plan or any parameter missed its criterion. A second red-cell
unit sampled below the haemoglobin floor drags that pass rate to
1/2 against its 90% criterion:

```bash
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-05-06 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 donation assess D-2 --id A-2 --on 2026-12-21 --haemoglobin 150
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-2 --donor D-2 --type whole_blood --volume-ml 450 --haemoglobin 150 --collected-at 2026-12-21T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-2 --at 2026-12-21T11:00 --yield red_cells:260 --yield plasma:220
uv run veinline --db service.db --actor tech-1 component-qc sample --id QC-3 --unit DON-2-RC1 --sampled-at 2026-12-24T11:00 --measure volume_ml=260 --measure haemoglobin_g=35 --measure haematocrit=0.55 --measure leucocyte_count_1e6=0.4 # exit 1
uv run veinline --db service.db component-qc summary --month 2026-12 --component-type red_cells # exit 1
```

