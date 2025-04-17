# Therapeutic apheresis

Therapeutic apheresis treats a patient rather than collecting from a
donor: plasma exchange, red-cell exchange, platelet depletion,
leukodepletion, and photopheresis. Veinline registers the patient as
an opaque reference with a diagnosis category, an exact weight, and
a haematocrit — never a name — then plans a course of sessions,
prescribes each session's volume from those figures, and records
what was actually done, on which machine, with what replacement,
and anything that went wrong.

## The arithmetic

Volumes are exact fractions, never floats. Total blood volume is
70 ml/kg; plasma volume is its non-cellular share and red-cell
volume its cellular share. For a 70 kg patient at haematocrit 0.40
that is 4900 ml of blood, 2940 ml of plasma, and 1960 ml of red
cells.

| Procedure          | Prescription                                              |
| ------------------ | --------------------------------------------------------- |
| Plasma exchange    | 0.5–2.0 plasma volumes removed (`--plasma-volumes`)       |
| Red-cell exchange  | donor red cells leaving a fraction of patient cells       |
| Platelet depletion | 1.5 blood volumes processed by default                    |
| Leukodepletion     | 2.0 blood volumes processed by default                    |
| Photopheresis      | 1.5 blood volumes processed by default                    |

A red-cell exchange is prescribed by `--fraction-remaining`: under
continuous well-mixed exchange the donor volume is
`-red_cell_volume x ln(fraction_remaining)`, computed as a 28-digit
decimal from the exact inputs and rounded up. Leaving 30% of this
patient's cells takes 2360 ml of donor red cells. Every target
rounds up to the whole millilitre, so a prescription never
under-exchanges.

Replacement is counted in whole presentations, rounded up: 500 ml
albumin bottles or 250 ml plasma units replace removed plasma
volume for volume, and donor units replace exchanged red cells by
their 180 ml red-cell content. Depletion and photopheresis return
the patient's own cells, so no replacement is counted for them.

`therapeutic volume` answers the prescription question on its own,
from a registered patient or a bare weight and haematocrit:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 apheresis machine-add --id APH-1 --site "North Hall" --procedures plasma,red_cell_exchange
uv run veinline --db service.db --actor nurse-1 therapeutic patient-add --ref TP-1 --diagnosis neurological --weight-kg 70 --haematocrit 0.40 --at 2026-12-24T09:30
uv run veinline --db service.db therapeutic volume --patient TP-1 --procedure plasma_exchange --plasma-volumes 1.5
uv run veinline --db service.db therapeutic volume --weight-kg 70 --haematocrit 0.40 --procedure red_cell_exchange --fraction-remaining 0.3
uv run veinline --db service.db therapeutic patients
```

The 1.5-volume plasma exchange above targets 4410 ml and needs
9 albumin bottles (4500 ml supplied); with `--replacement plasma`
it would need 18 plasma units instead.

## Courses and sessions

A course fixes the procedure, the planned number of sessions, the
interval, and the prescription multiple, so every session targets
the same volume. `courses` reports progress against the plan: only
completed sessions count down, a stopped session is recorded but
does not fulfil a planned one, and the next due date follows the
last session actually performed once treatment has started. The
session that completes the planned total closes the course.

Sessions name a registered apheresis machine — the same registry
donor appointments use — and only an active machine may take one.
The recorded volume is on the procedure's basis (plasma removed,
donor red cells exchanged, or whole blood processed). Replacement
units default to enough to cover the recorded volume; a completed
session whose stated replacement does not cover it is refused
(exit `1`), while a stopped session may have given less but must
say why it stopped in `--notes`.

```bash
uv run veinline --db service.db --actor nurse-1 therapeutic course-add --id CRS-1 --patient TP-1 --procedure plasma_exchange --sessions 5 --interval-days 2 --starts-on 2026-12-28 --plasma-volumes 1.5 --at 2026-12-24T10:00
uv run veinline --db service.db therapeutic courses --patient TP-1
uv run veinline --db service.db --actor nurse-1 therapeutic session-record --id THS-1 --course CRS-1 --machine APH-1 --processed-ml 4410 --at 2026-12-28T10:00
uv run veinline --db service.db therapeutic sessions --course CRS-1
uv run veinline --db service.db therapeutic courses --patient TP-1
```

## Adverse events

Anything that goes wrong during a session is recorded against that
session, with its kind (hypotension, citrate toxicity, allergic
reaction, vascular access, bleeding, fever, or other), severity,
and the action taken. The event must fall within a day of the
session start; an event dated before the procedure or days after
it belongs to a different record.

```bash
uv run veinline --db service.db --actor nurse-1 therapeutic adverse-record --id ADV-1 --session THS-1 --kind citrate_toxicity --severity moderate --action "calcium gluconate given" --at 2026-12-28T11:00
uv run veinline --db service.db therapeutic courses --patient TP-1
```
