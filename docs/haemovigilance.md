# Haemovigilance: adverse reactions and sibling recall

When a hospital transfuses a unit and the patient reacts, the
hospital reports an adverse event against that unit. The report is
anchored to the issue record: the unit must be issued, the reporting
hospital must be the hospital it was issued to, and the report cannot
predate the issue. Each event records the onset timing (`immediate`
or `delayed`), the reaction type (`febrile`, `allergic`,
`haemolytic`, `trali`, `taco`, `bacterial`, or `other`), severity
(`mild`, `moderate`, `severe`), imputability (`definite`,
`probable`, `possible`, `unlikely`, `excluded`), and the patient
outcome (`recovered`, `recovering`, `sequelae`, `fatal`, `unknown`;
a fatal outcome is always recorded as severe).

An event moves `reported` → `under_investigation` → `concluded`.
Concluding requires findings and may revise the imputability and
outcome from the hospital's first assessment.

The example below follows one donation whose red cells are issued
while its plasma stays in stock (see `orders-and-dispatch.md` for the
ordering path and `testing-and-release.md` for the release panel):

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group A+ --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 test record DON-1 --code abo_rh_confirmation --stage initial --result negative --confirmed-group A+ --performed-at 2026-12-20T12:00
uv run veinline --db service.db --actor tech-1 test record DON-1 --code antibody_screen --stage initial --result negative --performed-at 2026-12-20T12:01
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_antigen_antibody --stage initial --result negative --performed-at 2026-12-20T12:02
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-20T12:03
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_surface_antigen --stage initial --result negative --performed-at 2026-12-20T12:04
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_nat --stage initial --result negative --performed-at 2026-12-20T12:05
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_antibody --stage initial --result negative --performed-at 2026-12-20T12:06
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_nat --stage initial --result negative --performed-at 2026-12-20T12:07
uv run veinline --db service.db --actor tech-1 test record DON-1 --code syphilis --stage initial --result negative --performed-at 2026-12-20T12:08
uv run veinline --db service.db --actor tech-1 test release DON-1
uv run veinline --db service.db --actor nurse-1 hospital add --id H-1 --name "North General" --contact lab@north
uv run veinline --db service.db --actor nurse-1 order place --id ORD-1 --hospital H-1 --urgency urgent --placed-at 2026-12-21T09:00 --required-by 2026-12-21T21:00 --placed-by lab-north --line red_cells:A+:PAT-77:1
uv run veinline --db service.db --actor tech-1 order allocate ORD-1 --at 2026-12-21T11:00
uv run veinline --db service.db --actor tech-1 order crossmatch AL-ORD-1-L1-1 --result compatible --performed-at 2026-12-21T11:30 --performed-by tech-1
uv run veinline --db service.db --actor tech-1 dispatch issue ORD-1 --id ISS-1 --at 2026-12-21T12:00
```

## Reporting and investigating

The hospital reports rigors and dark urine three hours after issue —
a probable haemolytic reaction. `vigilance show` includes the recall
decision for the event as it currently stands:

```bash
uv run veinline --db service.db --actor nurse-1 vigilance report --id AE-1 --unit DON-1-RC1 --hospital H-1 --reported-at 2026-12-21T15:00 --onset immediate --type haemolytic --severity severe --imputability probable --outcome recovering --description "rigors and dark urine"
uv run veinline --db service.db vigilance list --status reported
uv run veinline --db service.db vigilance show AE-1
uv run veinline --db service.db --actor tech-1 vigilance investigate AE-1 --notes "samples requested from H-1"
```

## Sibling recall

Whether sibling units from the same donation are recalled is a rule,
not a judgement call at the keyboard:

- `definite`/`probable` haemolytic, TRALI, or bacterial reactions
  always recall — their cause can sit in the donation itself.
- A merely `possible` one recalls only when severe, as a precaution
  while the investigation runs.
- A severe `other` reaction recalls on any live imputability; its
  mechanism is not yet known to be recipient-side.
- Febrile, allergic, and TACO reactions never recall siblings: they
  are recipient-side, so quarantining stock protects no one.
- `unlikely`/`excluded` never recalls: the transfusion is cleared.

Recall follows component lineage, so split children and pools
containing the donation's material count as siblings. Available and
reserved siblings are quarantined (a reservation is cancelled and
its order and hospital recorded for notification); siblings already
issued elsewhere are listed with their order and hospital to notify.
Finding siblings in stock or already issued is a partial answer:
the command exits `1` with the full report. Here the plasma sibling
is quarantined:

```bash
uv run veinline --db service.db --actor tech-1 vigilance recall AE-1 --at 2026-12-21T16:00 # exit 1
uv run veinline --db service.db component list --status quarantined
```

A second recall for the same event is refused; the stored recall and
its quarantined units stay visible on `vigilance show`. When the
decision is no recall, the command exits `0`, moves nothing, and
audits the decision and its reason.

## Concluding

The investigation concludes with findings and, where the evidence
moved it, the final imputability and outcome:

```bash
uv run veinline --db service.db --actor tech-1 vigilance conclude AE-1 --findings "DAT positive; clerical error excluded" --imputability definite --outcome recovered --at 2026-12-23T09:00
uv run veinline --db service.db vigilance show AE-1
uv run veinline --db service.db vigilance list --hospital H-1
```

Every mutation requires `--actor` and writes its audit row in the
same transaction as the change, including each quarantined sibling
and each cancelled reservation.
