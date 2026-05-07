# Transfusion threshold decision support

`thresholds` judges one component decision for one patient against
the exact policy threshold for its indication or procedure, and
classifies it `appropriate`, `appropriate_with_override`,
`borderline`, or `inappropriate`. `assess` only judges (a read, no
`--actor`); `record` stores the same decision under the actor with
its audit row; `summary` reports one decision or the aggregate
picture. All three print the full payload and exit `1` when a
decision in scope is inappropriate; borderline and justified
overrides exit `0`, unusable input exits `2`. The line itself never
triggers: exactly at a threshold is borderline (reassess), below it
— above it for INR — is indicated.

## Red cells: haemoglobin thresholds (g/L)

| Indication | Threshold | Target |
|---|---|---|
| `stable_restrictive` | 70 | 80 |
| `cardiac_surgery`, `orthopaedic_surgery`, `cardiovascular_disease`, `symptomatic_anaemia` | 80 | 90 |
| `acute_coronary_syndrome` | 80, consider band to 90 | 90 |
| `active_bleeding`, `haemodynamic_instability` | physiology, no line | 80 |

In the ACS band (80–90) giving is borderline unless a documented
override (for example `cardiac_ischaemia`) makes it
`appropriate_with_override`. Estimated units to target assume
10 g/L per unit, but single-unit policy still applies: give one,
reassess haemoglobin and symptoms 15–240 minutes later, then decide
again. Multiple units without `--reassessed` are inappropriate
outside bleeding/instability exceptions.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db thresholds assess --patient PAT-1 --component-type red_cells --context stable_restrictive --hb-g-l 65 --units 1
uv run veinline --db service.db thresholds assess --patient PAT-1 --component-type red_cells --context acute_coronary_syndrome --hb-g-l 85 --units 1 --override-reason cardiac_ischaemia --override-justification "ongoing chest pain with ECG changes"
uv run veinline --db service.db thresholds assess --patient PAT-1 --component-type red_cells --context stable_restrictive --hb-g-l 60 --units 2 # exit 1
```

## Platelets: thresholds by procedure (x10^9/L)

| Procedure | Threshold | Target |
|---|---|---|
| `prophylaxis` | 10 | 20 |
| `prophylaxis_high_risk`, `central_venous_catheter` | 20 | 30 |
| `lumbar_puncture` | 40 | 50 |
| `major_surgery`, `platelet_active_bleeding` | 50 | 75 |
| `neurosurgery`, `posterior_eye_surgery`, `intracranial_bleeding` | 100 | 125 |
| `platelet_dysfunction` | function, no line | 75 |

One adult therapeutic dose, then a platelet count and increment
10–60 minutes later; estimated doses assume +30 x10^9/L per dose.
Giving at 60 before major surgery without an override (for example
`antiplatelet_therapy`) is inappropriate:

```bash
uv run veinline --db service.db thresholds assess --patient PAT-1 --component-type platelets --context major_surgery --platelet-count 60 --units 1 # exit 1
uv run veinline --db service.db --actor nurse-1 thresholds record --id TH-1 --patient PAT-1 --component-type platelets --context major_surgery --platelet-count 42 --units 1 --at 2026-12-25T09:00
```

## Plasma and fibrinogen

Plasma is indicated for `plasma_active_bleeding` or
`plasma_pre_procedure` when INR is above 1.5, dosed at exactly
15 mL/kg (`--weight-kg` is required; 70 kg is 1050 mL, five
250 mL units, appropriate range three to five), with INR/APTT
rechecked 30–60 minutes later. `massive_transfusion` is
ratio-driven with no INR line. `warfarin_reversal` is borderline by
construction — PCC is first-line, so plasma needs the
`pcc_unavailable` override. `inr_correction_without_bleeding` and
`plasma_volume_expansion` are never indicated; no justification
makes volume expansion appropriate. Cryoprecipitate thresholds are
fibrinogen below 1.5 g/L (`fibrinogen_bleeding`,
`fibrinogen_cardiac_surgery`, `trauma_bleeding`, target 2) and
below 2 g/L in `obstetric_bleeding` (target 2.5), one pool at a
time with fibrinogen rechecked 30–60 minutes later, estimated at
+0.5 g/L per pool.

```bash
uv run veinline --db service.db thresholds assess --patient PAT-2 --component-type plasma --context plasma_active_bleeding --inr 1.6 --weight-kg 70 --units 4
uv run veinline --db service.db thresholds assess --patient PAT-2 --component-type cryoprecipitate --context obstetric_bleeding --fibrinogen 1.9 --units 1
uv run veinline --db service.db --actor nurse-1 thresholds record --id TH-2 --patient PAT-2 --component-type plasma --context plasma_volume_expansion --inr 1.1 --weight-kg 70 --units 2 --at 2026-12-25T10:00 # exit 1
```

## Overrides and summary

Departing from a threshold — giving above it, or withholding below
it — is captured, never silent: `--override-reason` (for example
`symptomatic`, `patient_refusal`, `palliative_care`,
`clinician_judgement`) plus a justification of at least ten
characters, stored verbatim and named in the audit row. A reason
that does not fit the departure (refusal cited for giving, symptoms
cited for withholding) does not rescue the classification.
`thresholds summary` aggregates every recorded decision —
classification counts, exact inappropriate rate, overrides,
single-unit breaches and compliance rate, per-component counts —
narrowable by `--patient`, `--component-type`, and
`--classification`, exiting `1` while any decision in scope is
inappropriate:

```bash
uv run veinline --db service.db thresholds summary TH-1
uv run veinline --db service.db --json thresholds summary # exit 1
uv run veinline --db service.db thresholds summary --component-type platelets
```
