# Neonatal and paediatric transfusion

Babies are not small adults: volumes are prescribed by weight, the
unit must meet stricter rules, and repeated small transfusions from
many donors multiply exposure. Veinline therefore registers the
patient as an opaque reference with an exact weight in grams,
calculates the dose as an exact fraction, and reserves a dedicated
aliquot set — several small bags split from one parent unit for one
infant, so a course of top-ups exposes the baby to a single donor.

Dose policy (ml/kg, exact; the drawn aliquot rounds up to the whole
millilitre so rounding never under-doses):

| Component       | Dose | Ceiling per aliquot |
| --------------- | ---- | ------------------- |
| Whole blood     | 10   | 20                  |
| Red cells       | 15   | 20                  |
| Plasma          | 10   | 20                  |
| Platelets       | 10   | 15                  |
| Cryoprecipitate | 5    | 10                  |

For a baby of 28 days or younger the rules are not optional: red
cells must be irradiated, cellular components must be CMV-negative
(an unrecorded CMV flag refuses, exactly as a positive one does),
and cellular components must be fresh — collected within 7 days.
Older infants and children take the requirements the order states:
`--irradiated`, `--cmv-negative`, `--max-age-days`, and repeatable
`--antigen K` for antigen-negative units.

The path below releases one O- red-cell unit (the nine panel results
make the donation releasable; see `testing-and-release.md`),
irradiates it, records its CMV flag, and registers a 2.5 kg baby
born four days ago:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 test record DON-1 --code abo_rh_confirmation --stage initial --result negative --confirmed-group O- --performed-at 2026-12-20T12:00
uv run veinline --db service.db --actor tech-1 test record DON-1 --code antibody_screen --stage initial --result negative --performed-at 2026-12-20T12:01
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_antigen_antibody --stage initial --result negative --performed-at 2026-12-20T12:02
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-20T12:03
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_surface_antigen --stage initial --result negative --performed-at 2026-12-20T12:04
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_nat --stage initial --result negative --performed-at 2026-12-20T12:05
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_antibody --stage initial --result negative --performed-at 2026-12-20T12:06
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_nat --stage initial --result negative --performed-at 2026-12-20T12:07
uv run veinline --db service.db --actor tech-1 test record DON-1 --code syphilis --stage initial --result negative --performed-at 2026-12-20T12:08
uv run veinline --db service.db --actor tech-1 test release DON-1
uv run veinline --db service.db --actor tech-1 component process DON-1-RC1 --action irradiate --at 2026-12-21T09:00
uv run veinline --db service.db --actor tech-1 neonatal cmv-record --unit DON-1-RC1 --result negative --at 2026-12-21T10:00
uv run veinline --db service.db --actor nurse-1 neonatal patient-add --ref BABY-1 --blood-group O- --date-of-birth 2026-12-20 --weight-kg 2.5 --at 2026-12-24T09:30
uv run veinline --db service.db neonatal patients
```

## Volumes

`neonatal volume` answers from a registered patient or a bare
weight. The red-cell dose is 2.5 kg x 15 ml/kg = 37.5 ml exact,
drawn as 38 ml. `--exchange` calculates an exchange transfusion
from the blood-volume factor (85 ml/kg for a term baby, nearer 95
preterm): a double-volume exchange for this baby is 425 ml.

```bash
uv run veinline --db service.db neonatal volume --patient BABY-1 --component-type red_cells
uv run veinline --db service.db neonatal volume --weight-kg 2.5 --exchange
uv run veinline --db service.db neonatal volume --weight-kg 1.2 --exchange --blood-volume-ml-per-kg 95 --exchange-volumes 3/2
```

## Plan and reserve a dedicated set

`neonatal plan` is read-only: it names the unit it would take
(exact group first, then first-expiry-first-out), the aliquot
volumes, the remainder, and — when nothing is suitable — exits `1`
with refusal counts such as `unit_too_old` or `cmv_requirement_unmet`
so the reason is visible to scripts. Seven 38 ml aliquots plus the
5 ml split loss account for the 280 ml parent within 9 ml; a plan
that would waste more than 30 ml of the parent is refused, so pick
more aliquots or a smaller unit. The remainder of a dedicated set is
never returned to stock for another patient.

`neonatal reserve` re-runs selection inside the write transaction
and splits the parent into child units `DON-1-RC1-N1` ... born
`reserved` for this baby, so general allocation cannot take them.
Closed-system satellite packs keep the parent expiry; add
`--open-system` and expiry shortens from opening (24 hours for red
cells, plasma, and whole blood; 4 hours for platelets; 6 hours for
cryoprecipitate). When no unit is suitable, `reserve` exits `1`
with the same payload as `plan` and writes nothing.

```bash
uv run veinline --db service.db neonatal plan --patient BABY-1 --irradiated --cmv-negative --max-age-days 7 --aliquots 7 --at 2026-12-24T09:30
uv run veinline --db service.db --actor tech-1 neonatal reserve --patient BABY-1 --irradiated --cmv-negative --max-age-days 7 --aliquots 7 --at 2026-12-24T09:30
uv run veinline --db service.db neonatal plan --patient BABY-1 --irradiated --cmv-negative --max-age-days 7 --aliquots 7 --at 2026-12-24T10:00 # exit 1
```

## Issue, transfuse, and count exposure

Each aliquot is issued and transfused on its own row. When the
hospital-order path already issued the unit, pass `--issue-id` and
the aliquot links to that issue note after checking it names this
unit for this patient; likewise `--transfusion-id` links an
existing transfusion record that must describe this aliquot.
`neonatal exposure` then reports the distinct donors the baby was
actually exposed to (issued or transfused aliquots), apart from
donors whose aliquots are still only reserved:

```bash
uv run veinline --db service.db --actor nurse-1 neonatal aliquot-issue NEO-BABY-1-1-A1 --at 2026-12-24T11:30
uv run veinline --db service.db --actor nurse-1 neonatal aliquot-transfuse NEO-BABY-1-1-A1 --at 2026-12-24T12:30
uv run veinline --db service.db neonatal exposure --patient BABY-1
uv run veinline --db service.db neonatal sets --patient BABY-1
uv run veinline --db service.db neonatal aliquots --patient BABY-1 --status reserved
```

A growing baby outgrows the registration weight within days, and a
dose from a stale weight under-doses, so record the new weight as it
changes; later plans calculate from the latest figure:

```bash
uv run veinline --db service.db --actor nurse-1 neonatal patient-weight --patient BABY-1 --weight-kg 2.8 --at 2026-12-28T09:30
uv run veinline --db service.db neonatal volume --patient BABY-1 --component-type red_cells
```
