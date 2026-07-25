# Bedside transfusion administration

`administration` records the last metre of the vein-to-vein chain:
one prescribed unit, one patient, the two-person bedside check, the
infusion itself, scheduled vitals, and the final volume account.
Consent and indication are on the prescription before the unit is
spiked; `--consent-confirmed` is required, and a prescribed rate
too slow to finish inside the component maximum is refused at
`plan` with `administration_prescribed_rate_too_slow`.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 administration plan EP-1 --ref PAT-9 --unit U-100 --component-type red_cells --indication "symptomatic anaemia" --volume-ml 280 --rate-ml-hr 400 --consent-confirmed --at 2027-01-01T09:00
uv run veinline --db service.db --actor nurse-1 administration vitals EP-1 OBS-1 --phase baseline --temperature-c 36.5 --pulse 72 --systolic 120 --diastolic 80 --at 2027-01-01T09:05
uv run veinline --db service.db --actor nurse-1 administration check EP-1 CHK-1 --checker-one nurse-1 --checker-two nurse-2 --unit-match --patient-match --at 2027-01-01T09:10
uv run veinline --db service.db --actor nurse-1 administration start EP-1 EV-1 --at 2027-01-01T09:15
uv run veinline --db service.db --actor nurse-1 administration vitals EP-1 OBS-2 --phase fifteen_minute --temperature-c 36.6 --pulse 74 --systolic 118 --diastolic 79 --at 2027-01-01T09:30
uv run veinline --db service.db --actor nurse-1 administration complete EP-1 EV-2 --infused-ml 280 --at 2027-01-01T10:00
uv run veinline --db service.db --actor nurse-1 administration vitals EP-1 OBS-3 --phase completion --temperature-c 36.7 --pulse 76 --systolic 122 --diastolic 81 --at 2027-01-01T10:05
uv run veinline --db service.db administration standing EP-1 --at 2027-01-01T10:05
```

## Two checkers, or no start

The bedside check names two different people; the same identifier
twice answers `administration_checkers_not_distinct`. Unit and
patient identity are affirmed separately (`--unit-match`,
`--patient-match`); a missing affirmation is recorded as the
mismatch it is — `administration_unit_identity_mismatch` or
`administration_patient_identity_mismatch` — exits `1`, and blocks
`start` with the same code until a later check passes. A failed
check is kept in the record, never overwritten. Baseline vitals
are also required before `start`
(`administration_baseline_vitals_missing`).

## Two clocks

Interruptions (`interrupt` with a reason, then `resume`) pause the
infusion clock but never the maximum-duration clock: red cells,
whole blood, and plasma finish within 240 wall minutes of the
start, platelets and cryoprecipitate within 60, however long the
pauses. `standing` reports both clocks, the minutes remaining, and
`administration_max_duration_exceeded` once breached; resuming
past the maximum is blocked — the episode is abandoned with
`--wastage-reason max_duration_exceeded` instead.

## Vitals against the patient's own baseline

Observations are due at baseline, fifteen minutes, hourly while
running, and completion; `standing` names each missing set
(`administration_hourly_vitals_missing` and friends, with due and
recorded hourly counts). Each set is judged against baseline:
a temperature rise of at least 1.0°C reaching 38.0°C is
`administration_temperature_reaction_suspect`, a pulse rise of 20
or a systolic fall of 30 is likewise suspect, and lesser moves
still answer with warning codes — never a silent abnormal.
Temperature is exact to a tenth of a degree.

## Volume to the millilitre

`complete` requires the full prescribed volume
(`administration_incomplete_volume` otherwise); partial episodes
end with `abandon` and a wastage reason, and `standing` accounts
prescribed, infused, residual, and wasted millilitres with the
exact mean rate. A rate more than 25% from prescribed is named
`administration_rate_above_prescribed` or
`administration_rate_below_prescribed`. Infused volume never
decreases and never exceeds the prescription.
