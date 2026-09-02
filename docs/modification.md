# Component modification orders

`modification` prescribes processing of one component unit as an
order with a segregated lifecycle: `requested -> approved ->
in_progress -> completed`, or `rejected`/`cancelled` with a stated
reason. The approver (and rejecter) is never the requester
(`modification_self_approval`), one open order per unit is enforced,
and the unit row is only touched at completion, in the same
transaction as the order and its audit rows. Pathogen reduction is
not ordered here: it has its own method protocols, and naming it
refuses with `modification_pathogen_reduction_handoff` pointing at
`pathogen treat`.

## Types, components, and exact parameters

| Type | Components | Parameters |
| ---- | ---------- | ---------- |
| `irradiation` | whole blood, red cells, platelets | `--dose-gy` 25..50 |
| `washing` | red cells, platelets | `--wash-cycles` 1..3 |
| `volume_reduction` | red cells, platelets | `--target-volume-ml` 40%..90% of parent |
| `aliquoting` | red cells | `--aliquots` 2..8 volumes of 10..60 ml |
| `leukodepletion_pre_storage` | cellular | `--filter-lot`, within 48h of collection |
| `leukodepletion_post_storage` | cellular | `--filter-lot` |

Any other pairing refuses with
`modification_not_allowed_for_component`. Parameters are exact: a
dose of 24 Gy refuses (`modification_dose_out_of_range`) rather than
clamping to 25, and a parameter belonging to another type refuses
with `modification_parameter_not_applicable`. Leukodepletion records
the measured `--residual-leukocytes` at completion; a count at or
over 1,000,000 is a failed filtration and refuses.

An order is accepted only with enough shelf life remaining to do
the work and transfuse: 48 hours for irradiation and pre-storage
leukodepletion, 24 for aliquoting, 12 for washing, volume
reduction, and post-storage leukodepletion
(`modification_insufficient_shelf_life`). Red cells are irradiated
within 14 days of collection
(`modification_irradiation_window_missed`).

## Expiry only ever shortens

- Irradiated red cells: 28 days after irradiation or the original
  expiry, whichever is sooner. Irradiated platelets and whole blood
  keep their original expiry.
- Washed components: 24 hours after completion, capped at the
  original expiry.
- Volume reduction and aliquoting: closed-system work keeps the
  original expiry; `--open-system` caps at 24 hours.
- Pre-storage leukodepletion keeps the original expiry;
  post-storage caps at 24 hours.

## Aliquots and residual arithmetic

Aliquoting writes one child unit per aliquot (`MO-1-A1`, ...),
inheriting the parent's group, donation, location, status, and
processing stamps, with `parent_unit_id` traceability; the parent
moves to `split` and can never be issued beside its children. The
arithmetic is exact: aliquot volumes plus the recorded residual
equal the parent volume (50+50+50+50+60 ml from 280 ml leaves a
20 ml residual), and a residual over 30 ml refuses so material
cannot vanish unrecorded.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor nurse-1 modification request MO-1 --unit DON-1-RC1 --type aliquoting --aliquots 50,50,50,50,60 --open-system --at 2026-12-22T09:00
uv run veinline --db service.db --actor tech-1 modification approve MO-1 --at 2026-12-22T09:05
uv run veinline --db service.db --actor tech-1 modification start MO-1 --at 2026-12-22T09:10
uv run veinline --db service.db --actor tech-1 modification complete MO-1 --at 2026-12-22T09:40
uv run veinline --db service.db modification show MO-1 --at 2026-12-22T10:00
uv run veinline --db service.db modification summary --at 2026-12-22T10:00
```

`show` exits `1` while an open order can no longer be performed
(expired unit or too little shelf life left), and `summary` exits
`1` while any open order is overdue. Conflicts such as
self-approval exit `1`; unusable input exits `2`.
