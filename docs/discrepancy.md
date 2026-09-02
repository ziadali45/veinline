# ABO/Rh discrepancy resolution

`discrepancy` works a grouping whose forward and reverse sides do not
mirror each other. Forward grouping tests the patient's cells against
anti-A, anti-B, anti-D, anti-A1 lectin and anti-A,B; reverse grouping
tests plasma against A1, B and O reagent cells, with an autocontrol.
Every grade `0` to `4` is recorded, plus mixed-field reactions, age,
any historical group, and the context that ranks causes: recent
transfusion, HSCT, hypogammaglobulinaemia, paraproteinaemia, and
sepsis or malignancy. The example is an acquired-B picture: strong
anti-A, a weak extra anti-B reaction, and anti-B antibody still
present in reverse grouping, in a septic patient.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 discrepancy open DIS-1 --ref PAT-9 --sample SMP-1 --age 70 --anti-a 4 --anti-b 1 --anti-d 4 --anti-a1 4 --anti-ab 4 --a1-cells 0 --b-cells 3 --o-cells 0 --sepsis-or-malignancy --priority urgent --at 2027-01-10T09:00
uv run veinline --db service.db discrepancy analyse DIS-1 --as-of 2027-01-10T10:00 # exit 1
uv run veinline --db service.db --actor nurse-1 discrepancy step DIS-1 STEP-1 repeat_washed_cells --finding acquired_b_confirmed --suggested-group A+ --at 2027-01-10T11:00
uv run veinline --db service.db discrepancy analyse DIS-1 --as-of 2027-01-10T11:30
uv run veinline --db service.db --actor nurse-1 discrepancy resolve DIS-1 --group A+ --at 2027-01-10T12:00
uv run veinline --db service.db discrepancy overdue --as-of 2027-01-10T14:00
```

## Classification and ranked causes

`analyse` names the forward group, the reverse group, and the
candidate ABO the grades depart from least, then classifies every
departure: `missing_antigen` or `weak_antigen` (a subgroup anti-A,B
still catches, a weak D), `missing_antibody` or `weak_antibody`
(age extremes and hypogammaglobulinaemia fade reverse reactions),
`extra_reaction` (acquired B, a cold autoantibody reacting with O
cells and the autocontrol, rouleaux from a paraprotein, or the
anti-H of a Bombay phenotype), and `mixed_field` (two cell
populations after transfusion or HSCT). Causes are ranked by rule
with their scores and reason codes, never asserted: the context
flags only move a cause up the list when the pattern fits it.

## No group on a guess

A group is assigned only when the grouping is concordant, when a
historical group and a clean, strong forward group agree in ABO and
Rh, or when a recorded resolution step suggests exactly that group.
`resolve` refuses any other group. While unresolved, `analyse`
exits `1` and component selection is the safe default: group O red
cells — O-negative while D is weak or absent, O-positive once D is
strong — with AB plasma and AB platelets, which cannot harm
whichever group the patient proves to be.

## Ordered steps and the SLA clock

Recommended steps run in bench order, excluding any already
recorded: historical group check, repeat with washed cells,
room-temperature incubation for weak antibodies and cold reactions,
lectin anti-A1 and anti-H, secretor saliva, and genotyping referral
last. Each step records its finding and, when it proves one, the
suggested group; an inconclusive step suggests nothing. Cases carry
a priority clock — four hours urgent, twenty-four routine — and
`overdue` lists unresolved cases past it, exiting `1` while any
stands. A resolved case is closed; a cancelled case assigns nothing.
