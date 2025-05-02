# Donor iron and ferritin

Whole-blood donation spends iron stores, and haemoglobin alone does
not show the spend until stores are already empty. Veinline records
donor ferritin results as exact fractions of ng/mL — never floats —
classifies iron status against sex-specific thresholds, adjusts the
donation interval for status and donation frequency, records
supplementation advice, and projects when a falling trend depletes
stores. Deficient or at-risk answers exit `1` with the payload still
printed, so scripts can branch on the code and read why.

## Thresholds

| Status     | Female (ng/mL) | Male (ng/mL) | Unspecified |
| ---------- | -------------- | ------------ | ----------- |
| Deficient  | below 15       | below 15     | below 15    |
| Borderline | 15 to below 30 | 15 to below 50 | 15 to below 50 |
| Adequate   | 30 to 150      | 50 to 300    | 50 to 150   |
| High       | above 150      | above 300    | above 150   |

The deficient line is the widely used 15 ng/mL iron-deficiency
cut-off. Borderline runs to the lower end of each sex's usual
reference range and high starts above its upper end. An unspecified
sex takes the cautious reading of both, so no donor is called
adequate on an assumption. The same 40 ng/mL is adequate for a
female donor and still borderline for a male donor.

## Recording results

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 ferritin record --id FER-1 --donor D-1 --ferritin 60 --assayed-on 2026-10-21
uv run veinline --db service.db --actor nurse-1 ferritin record --id FER-2 --donor D-1 --ferritin 45 --assayed-on 2026-11-20
uv run veinline --db service.db --actor nurse-1 ferritin record --id FER-3 --donor D-1 --ferritin 30 --assayed-on 2026-12-20
uv run veinline --db service.db ferritin history D-1 # exit 1
```

History already exits `1` here: the falling trend below puts Ada
at risk before her status leaves adequate. Each result names its assay (default `immunoassay`) and is audited
under the recording actor. A value outside the recordable range, a
future assay date, or a duplicate result id is refused (exit `2` or
`1` respectively); nothing is rounded or silently corrected.

## Status, interval, and deferral

`ferritin status` derives the whole picture on read: latest status,
red-cell donations in the last year (whole blood and double red
cells; platelet and plasma apheresis spend no iron), the adjusted
interval, trend, deferral recommendation, and supplementation plan.

The interval starts from the standard 84 days. Deficiency adds 84,
borderline adds 42, three donations in a year add 14 and four or
more add 28, and an adequate-but-low ferritin in a frequent donor
adds 28 more, capped at 224 days. Only deficiency recommends a
deferral — 90 days from the assay, with recheck on the same date.
Borderline donors keep donating on the extended interval; high
ferritin needs investigation, which is a referral, not a deferral.

Ada above is adequate at 30 ng/mL but falling fast, so she is
already at risk and both commands below exit `1`:

```bash
uv run veinline --db service.db ferritin status D-1 --on 2026-12-24 # exit 1
uv run veinline --db service.db ferritin at-risk --on 2026-12-24 # exit 1
```

## Trend and projected depletion

The trend is an exact least-squares slope over the donor's results.
Ada's three results fall at exactly 1/2 ng/mL per day, so depletion
— crossing the 15 ng/mL deficient line — projects to 2027-01-19,
30 days after her latest assay. A slope within 1 ng/mL per 30 days
reads as stable assay noise; one result, or several on one date,
reads as insufficient data rather than inventing a slope.

```bash
uv run veinline --db service.db ferritin trend D-1 # exit 1
```

At-risk means deficient or borderline outright, projected depletion
within 180 days, or frequent donation meeting a low-adequate value.
`ferritin at-risk` lists those donors most severe first, then lowest
ferritin, and exits `1` whenever the list is non-empty.

## Supplementation advice

The standing plan is ferrous sulfate 65 mg elemental iron daily for
90 days when deficient, alternate-day (3 doses a week) for 60 days
when borderline, dietary maintenance when adequate, and no iron —
investigate instead — when high. Advice actually given is recorded
against the donor, optionally tied to the result it was based on;
the dose is elemental iron per dose, not salt weight.

```bash
uv run veinline --db service.db --actor nurse-1 ferritin advise --id ADV-1 --donor D-1 --preparation ferrous_sulfate --elemental-iron-mg 65 --doses-per-week 3 --duration-days 60 --advised-on 2026-12-24 --based-on FER-3
uv run veinline --db service.db --actor nurse-1 ferritin record --id FER-4 --donor D-1 --ferritin 12.5 --assayed-on 2026-12-24 # exit 1
uv run veinline --db service.db ferritin status D-1 --on 2026-12-24 # exit 1
```

The 12.5 ng/mL result is deficient: recording it exits `1`, the
payload carries the 90-day deferral recommendation and the daily
supplementation plan, and the donor stays on the at-risk list until
a later result says otherwise.
