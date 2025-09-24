# Red-cell exchange planning

Red-cell exchange treats sickle-cell disease by removing the
patient's own red cells and replacing them with donor cells, bringing
haemoglobin S (HbS) down without raising haematocrit into
hyperviscosity. Veinline plans one exchange before a machine is
booked, records what was done, and judges the session on the measured
post-exchange HbS and haematocrit. The patient is an opaque reference,
never a name.

## The arithmetic

Patient blood volume is Nadler's formula from sex, height, and
weight — for men `0.3669 x height(m)^3 + 0.03219 x weight(kg) +
0.6041` litres, for women `0.3561 x height(m)^3 + 0.03308 x
weight(kg) + 0.1833` — kept as an exact fraction, never a float and
never a flat ml/kg rule. A 175 cm, 70 kg man has 4823.75 ml.

The fraction of patient cells remaining (FCR) follows from the HbS
and haematocrit targets. Post-exchange HbS is the remaining patient
haemoglobin over all haemoglobin present, so at equal mean cell
haemoglobin:

```text
post HbS = initial HbS x FCR x initial haematocrit / target haematocrit
FCR      = (target HbS / initial HbS) x (target / initial haematocrit)
```

Raising haematocrit dilutes HbS, so it allows a higher FCR. Donor red
cells retained are the target red-cell volume less the patient cells
left, and whole donor units are that volume divided by one unit's
red-cell content (unit volume x unit haematocrit), rounded up.

For this man at haematocrit 0.25 rising to 0.30, HbS 85% falling to
the usual 30% target: FCR is exactly 36/85 (42.4% of his cells may
remain), donor red cells retained are 936.38 ml, and 280 ml units at
haematocrit 0.60 (168 ml of red cells each) mean 6 units. The
projected post-exchange HbS is exactly 30%.

Target haematocrit above 0.33 is refused as a hyperviscosity risk, as
is a rise of more than 0.10 above the initial haematocrit. This is a
net-replacement calculation: a continuous-exchange machine also
removes some donor cells it has just infused, so the whole blood it
processes is recorded on the session, and the session is judged on
measured results, never on processed volume alone.

## Donor unit requirements

Every unit must be sickle-negative and leucodepleted, phenotype
matched at the plan's level — `rh_kell` (C, c, E, e, K) by default,
or `extended` (adding Fya, Fyb, Jka, Jkb, S, s) — and negative for
any antigens the patient has antibodies to, named with
`--antibody-antigens`. Units must be no older than
`--max-unit-age-days` (default 10). The requirement travels in the
plan payload so the laboratory can select against it, and
`exchange check-unit` judges one offered unit against it reason by
reason: ABO/Rh compatibility, sickle-negative and leucodepleted
labelling, phenotype matching, and age. Matching means the unit must
lack the matched antigens the patient lacks (`--patient-negative-
antigens`; without it, every matched antigen must be negative on the
unit) plus every antibody antigen. An antigen untyped on the unit is
missing, never assumed negative. A suitable unit exits `0`, an
unsuitable one exits `1` with its reason codes.

## Iron balance

Red cells carry about 1.18 mg of iron per millilitre. Exchange
removes iron with the patient's cells: this plan removes 820.32 mg
and infuses 1104.92 mg, a net gain of 284.60 mg because haematocrit
rises. A haematocrit-neutral exchange is exactly iron-neutral, where
a top-up transfusion of the same donor volume would leave all of its
iron in the patient. `summary` reports gross iron actually infused
beside the plans' planned net balance.

## Planning and recording

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 apheresis machine-add --id APH-1 --site "North Hall" --procedures red_cell_exchange
uv run veinline --db service.db --actor nurse-1 exchange plan --id RCE-1 --patient SCD-1 --indication acute_chest --sex male --height-cm 175 --weight-kg 70 --blood-group O+ --initial-haematocrit 0.25 --target-haematocrit 0.30 --initial-hbs-percent 85 --planned-on 2026-12-28 --at 2026-12-25T09:30
uv run veinline --db service.db exchange plans --patient SCD-1
uv run veinline --db service.db exchange check-unit --plan RCE-1 --unit U-1 --blood-group O- --sickle-negative --leucodepleted --negative-antigens C,c,E,e,K --age-days 6
uv run veinline --db service.db exchange check-unit --plan RCE-1 --unit U-2 --blood-group O- --age-days 6 # exit 1
uv run veinline --db service.db --actor nurse-1 exchange session --id EXS-1 --plan RCE-1 --machine APH-1 --units-used 6 --processed-ml 4200 --post-haematocrit 0.29 --post-hbs-percent 28 --at 2026-12-28T10:00
uv run veinline --db service.db exchange sessions --plan RCE-1
uv run veinline --db service.db exchange summary --patient SCD-1
```

Indications are `acute_chest`, `stroke`, `pre_operative`,
`chronic_programme`, `priapism`, `multiorgan_failure`, and `other`.
Sessions name a registered, active apheresis machine — the same
registry donor appointments use — and cannot predate their plan. A
stopped session must say why in `--notes`.

## When the target is missed

A session whose measured HbS is above target, whose haematocrit lands
outside 0.02 either side of target, or whose results are still
missing is recorded and audited, but answers exit `1` with the
assessment payload naming the reason codes. `summary` answers exit
`1` the same way when the latest completed session missed, or when
none has completed yet. Unusable input — a target haematocrit above
0.33, an unknown antigen, a missing `--actor` — exits `2`.

```bash
uv run veinline --db service.db --actor nurse-1 exchange plan --id RCE-2 --patient SCD-2 --indication stroke --sex female --height-cm 165 --weight-kg 60 --blood-group A+ --initial-haematocrit 0.24 --target-haematocrit 0.30 --initial-hbs-percent 90 --match-level extended --antibody-antigens K --planned-on 2026-12-29 --at 2026-12-25T10:00
uv run veinline --db service.db --actor nurse-1 exchange session --id EXS-2 --plan RCE-2 --machine APH-1 --units-used 5 --processed-ml 3600 --post-haematocrit 0.29 --post-hbs-percent 35 --at 2026-12-29T10:00 # exit 1
uv run veinline --db service.db exchange summary --patient SCD-2 # exit 1
```
