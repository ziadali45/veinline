# Patient blood management

Patient blood management (PBM) treats the patient's own blood as the
resource: find and treat pre-operative anaemia, reduce surgical blood
loss, salvage what is shed, and transfuse restrictively one unit at a
time. Veinline records each element against an opaque patient
reference — never a name — and scores the bundle from the stored
records. Haemoglobin is an exact fraction of g/dL, never a float and
never g/L: a value typed as `120` is refused as implausible instead
of being read as a lethal haemoglobin. Anaemic, below-target, or
bundle-non-compliant answers exit `1` with the payload still printed.

## Screening thresholds

| Sex         | Anaemic below | Moderate below | Severe below |
| ----------- | ------------- | -------------- | ------------ |
| Female      | 12 g/dL       | 11 g/dL        | 8 g/dL       |
| Male        | 13 g/dL       | 12 g/dL        | 8 g/dL       |
| Unspecified | 13 g/dL       | 12 g/dL        | 8 g/dL       |

An unspecified sex takes the male lines, the cautious reading. The
optimisation target is higher where surgery will spend blood:
13 g/dL for major procedures, 13.5 g/dL for cardiac surgery
(cardiopulmonary bypass haemodilutes), and the anaemia line itself
for minor procedures. A patient can be non-anaemic yet below target,
and that still needs optimisation. Pre-operative iron deficiency is
ferritin below 30 ng/mL.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 pbm screen --id SCR-1 --patient PAT-1 --sex female --procedure major_orthopaedic --hb 11.5 --ferritin 20 --screened-on 2026-11-01 --surgery-on 2026-12-20 --weight-kg 70 # exit 1
```

PAT-1 is mildly anaemic and below the 13 g/dL target, so screening
exits `1`; the payload carries the iron recommendation and the
tranexamic acid assessment alongside the screening.

## Iron therapy and the bundle plan

Severe anaemia (below 8 g/dL) is a referral whatever the ferritin;
anaemia without iron deficiency needs investigation, not iron;
unknown ferritin must be measured before iron is prescribed. Iron
deficiency takes oral ferrous sulfate 65 mg on alternate days when
there are at least 28 days before surgery, and intravenous iron —
dosed by the Ganzoni deficit, weight × (target − actual Hb) × 2.4 +
500 mg, capped at 1000 mg an infusion — when there is not, when
haemoglobin is below 10 g/dL, or when oral iron is not tolerated.

`pbm plan` records the bundle plan, defaulting every element to the
recommendation; flags override individual elements, and incoherent
combinations are refused.

```bash
uv run veinline --db service.db --actor nurse-1 pbm plan --id PLAN-1 --screening SCR-1 --planned-on 2026-11-02
```

## Tranexamic acid

Tranexamic acid is indicated for every procedure category except
minor, dosed at 15 mg/kg capped at 1000 mg. Allergy, active
thromboembolism, disseminated intravascular coagulation,
subarachnoid haemorrhage, seizure history, and acquired colour
vision defect are absolute contraindications: recording `give` with
one is refused, and withholding for one removes the element from the
bundle denominator rather than failing it. A thromboembolism history
is a caution, and severe renal impairment halves the dose.
Contraindications are named with repeated `--contraindication` flags
on `pbm plan`.

## Cell salvage and transfusion episodes

Cell salvage suits a clean field with large expected loss — cardiac,
vascular, and major orthopaedic procedures. Volumes must satisfy
returned ≤ processed ≤ collected; a record returning zero exits `1`.

```bash
uv run veinline --db service.db --actor nurse-1 pbm salvage --id SAL-1 --screening SCR-1 --collected-ml 800 --processed-ml 500 --returned-ml 300 --on 2026-12-20
```

The restrictive threshold is 7 g/dL, or 8 g/dL after cardiac surgery
or with cardiac ischaemia or symptomatic anaemia; exactly at the
threshold the policy answer is reassess, not transfuse. Active
bleeding and haemodynamic instability bypass the threshold. The
single-unit policy is one unit, then reassessment before another;
multiple units comply only with that reassessment recorded, or under
a bleeding/instability exception.

```bash
uv run veinline --db service.db --actor nurse-1 pbm episode --id EPI-1 --screening SCR-1 --pre-hb 6.9 --units 1 --post-hb 7.5 --on 2026-12-21
```

## Bundle compliance

The bundle has six elements: screening at least 14 days before
surgery, iron therapy when optimisation is needed, tranexamic acid
when indicated and not contraindicated, cell salvage when the
procedure is eligible, restrictive-threshold episodes, and
single-unit episodes. Only applicable elements enter the denominator,
the score is an exact fraction, and compliant means every applicable
element — all-or-none.

```bash
uv run veinline --db service.db pbm compliance SCR-1
uv run veinline --db service.db pbm summary PAT-1 # exit 1
uv run veinline --db service.db pbm non-compliant
```

PAT-1's bundle is complete at 6/6, but `summary` still exits `1`:
she is anaemic, and the summary answers both questions. A second
patient screened with no plan, salvage, or episode scores 1/4 —
only timely screening — and joins the non-compliant list, worst
score first:

```bash
uv run veinline --db service.db --actor nurse-1 pbm screen --id SCR-2 --patient PAT-2 --sex female --procedure major_orthopaedic --hb 11 --ferritin 20 --screened-on 2026-11-01 --surgery-on 2026-12-20 --weight-kg 70 # exit 1
uv run veinline --db service.db pbm compliance SCR-2 # exit 1
uv run veinline --db service.db pbm non-compliant # exit 1
```
