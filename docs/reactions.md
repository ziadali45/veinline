# Transfusion reaction workups

Where `vigilance` tracks a hospital's adverse-event report and sibling
recall (see `haemovigilance.md`), `reactions` is the clinical workup
of one recipient reaction: what type it was, how severe, how strongly
the transfusion is implicated, which laboratory tests the type
requires, and when it must be reported by. The patient is an opaque
reference, never a name; the unit must exist, and a cited
`--transfusion` record must link that patient to that unit.

Reaction types are `febrile`, `allergic`, `anaphylaxis`, `trali`,
`taco`, `haemolytic_acute`, `haemolytic_delayed`, `hypotensive`, and
`septic`. Severity is graded 1-4 from the evidence and the pre/post
vital signs: grade 1 symptoms only, grade 2 treatment given with the
transfusion stopped, a prolonged stay, or a moderate vital flag
(temperature at least 39.0, systolic fall of 30 or below 90, SpO2
fall of 3 or below 90), grade 3 a life-threatening sign or
intervention (airway compromise, intubation, vasopressors, ICU,
organ failure, SpO2 below 85), grade 4 death. Vitals are exact
integers, temperature in tenths of a degree, spelled
`temp_tenths,systolic,diastolic,pulse,resp_rate,spo2`; fever is a
rise of at least 1.0 to at least 38.0.

Imputability (`definite`, `probable`, `possible`, `unlikely`,
`excluded`) is derived, never typed in: onset must fall inside the
type's window (4 hours for febrile/allergic/anaphylaxis/hypotensive,
6 for TRALI, 12 for TACO, 24 for acute haemolytic and septic, 28
days for delayed haemolytic), proving evidence (a repeat-group
mismatch or clerical error, the same organism cultured from patient
and unit) makes it definite, strong evidence (positive DAT,
identified antibody, donor antibody, raised BNP, raised tryptase,
one-sided cultures) makes it probable, a possible alternative cause
steps each down one level, and a definite alternative cause or
negative key tests step it to unlikely or excluded.

Every workup requires the core four tests — `clerical_check`,
`unit_inspection`, `repeat_group`, `dat` — plus a type panel:
cultures for febrile/septic, tryptase for allergic/anaphylaxis,
chest imaging, BNP and fluid-balance review (plus donor antibody
screens for TRALI) for the lung reactions, and the haemolysis panel
(antibody screen, eluate, LDH, bilirubin, haptoglobin, renal
function, coagulation, urine haemoglobin) for haemolytic reactions.
Reporting deadlines run from onset: grade 4 notify within 1 hour and
report within 24, grade 3 within 24 hours and 7 days, grade 2 within
3 and 14 days, grade 1 within 7 and 30 days.

For lung reactions the workup also scores TRALI against TACO:
bilateral infiltrates and donor antibody score 2 for TRALI, fluid
overload, raised BNP and diuretic response score 2 for TACO,
supporting signs score 1, onset within 6 hours favours TRALI and
6-12 hours TACO; a margin of 2 decides, both sides at 4 or more
without a margin is `both_possible`, anything else `indeterminate`.

The example derives one red-cell unit and reports a severe acute
haemolytic reaction against it. The report exits `1` because the
reaction is grade 3 and its workup is incomplete; the payload still
carries the full assessment:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group A+ --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor nurse-1 reactions report --id RX-1 --patient PAT-77 --unit DON-1-RC1 --type haemolytic_acute --onset-at 2026-12-21T10:00 --reported-at 2026-12-21T11:00 --onset-minutes 45 --symptoms "rigors and dark urine" --pre-vitals 370,120,80,72,16,98 --post-vitals 390,85,60,110,28,88 --evidence repeat_group_mismatch,icu_admission --completed-tests clerical_check,repeat_group,dat # exit 1
uv run veinline --db service.db reactions workup RX-1 # exit 1
```

Completing checklist tests appends them one at a time (a completed
test is never un-done, and recording one needs an operator actor);
the workup stays exit `1` while tests are missing or the grade is
severe:

```bash
uv run veinline --db service.db --actor tech-1 reactions workup RX-1 --complete-test antibody_screen --result anti-K --at 2026-12-21T13:00 # exit 1
uv run veinline --db service.db --actor tech-1 reactions workup RX-1 --complete-test eluate --result anti-K --at 2026-12-21T14:00 # exit 1
```

`summary` reports exact rates per 1000 units transfused by type and
grade over a period (the denominator is the period's transfusion
records unless `--units-transfused` states the hospital return), and
exits `1` while the period holds a severe or incompletely worked-up
reaction:

```bash
uv run veinline --db service.db reactions summary --from 2026-12-01 --to 2026-12-31 --units-transfused 4000 # exit 1
```

Every mutation requires `--actor` and writes its audit row in the
same transaction as the change.
