# Laboratory sample chain of custody

Every laboratory sample is registered once against an opaque source
reference (a donation, patient, or request identifier — never a name),
with its type, container, collection moment and collector, and exact
volume in millilitres. From registration the sample moves through
recorded handovers: `transfer` dispatches it from one holder to the
next, `receive` closes the handover with the condition and exact
temperature seen on receipt, and `accept` judges it at the bench.
An accepted sample may yield aliquots (`aliquot`), each a child sample
linked to its parent and sharing the parent's volume and retention
deadline. `timeline` shows the whole chain.

Acceptance criteria belong to the sample type, and every failing
criterion is named in a fixed order: `mislabelled`, `wrong_container`,
`haemolysed`, `clotted`, `insufficient_volume`, `expired_transit_time`,
`temperature_out_of_range`. Haemolysis and clotting only reject the
types they spoil — serum is expected to clot, and a haemolysed cord
sample still groups. Bounds are inclusive and exact: a sample at
exactly its minimum volume, transit deadline, or temperature bound is
accepted, and the decision payload carries the exact transit minutes,
volume shortfall, and temperature deviation as fractions.

| Type | Container | Min ml | Max transit | Band °C | Retention |
| ---- | --------- | ------ | ----------- | ------- | --------- |
| `edta_whole_blood` | `edta_tube` | 3 | 72h | 2–8 | 7 days |
| `citrate_plasma` | `citrate_tube` | 1.8 | 4h | 18–25 | 2 days |
| `serum` | `serum_tube` | 2 | 24h | 2–8 | 7 days |
| `heparin_plasma` | `heparin_tube` | 2 | 8h | 2–8 | 3 days |
| `cord_blood` | `edta_tube` | 1 | 48h | 2–8 | 7 days |

Condition flags seen on receipt merge into the acceptance decision,
and the receipt temperature stands unless the bench measures its own.
A rejected sample is kept 24 hours from the decision so the rejection
can be queried with the sender; an accepted one for its type's
retention from collection. `retention-due` lists samples past their
deadline and `dispose` closes the chain once it has passed — disposal
before then is refused.

The timeline derives custody gaps from the holder chain on every
read. The collector accounts for the sample until the first dispatch
and each receiver until they dispatch it on, so a dispatch by anyone
else leaves an `unaccounted_holder` interval, a dispatch before the
previous receipt is `overlapping_custody`, and a transfer still open
past the type's transit limit at the `--at` moment is
`receipt_overdue`. Gaps are recorded, never refused at dispatch: the
evidence is the point. Each gap carries its exact duration in minutes.

Accepting a sample that fails its criteria, a timeline showing a
rejected sample or any gap, and a non-empty `rejected` list all exit
1 with the full payload; unusable input exits 2, and state conflicts
or unknown identifiers exit 1 with a stable error code, as everywhere
else.

The walkthrough registers an EDTA sample, hands it to the laboratory,
accepts it, derives an aliquot, then registers a short clotted sample
that is rejected, listed, and disposed of after its 24 hours:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor ward-1 custody register --id SMP-1 --type edta_whole_blood --source-ref DON-1 --collected-at 2026-12-24T08:00 --collected-by ward-1 --container edta_tube --volume-ml 4.5
uv run veinline --db service.db --actor ward-1 custody transfer SMP-1 --id TR-1 --from ward-1 --to lab-1 --dispatched-at 2026-12-24T09:00
uv run veinline --db service.db --actor lab-1 custody receive TR-1 --at 2026-12-24T10:00 --temperature-celsius 5.5
uv run veinline --db service.db --actor lab-1 custody accept SMP-1 --at 2026-12-24T11:00
uv run veinline --db service.db --actor lab-1 custody aliquot SMP-1 --id SMP-1A --volume-ml 1.5 --at 2026-12-24T12:00
uv run veinline --db service.db custody timeline SMP-1 --at 2026-12-24T12:30
uv run veinline --db service.db --actor ward-1 custody register --id SMP-2 --type edta_whole_blood --source-ref DON-2 --collected-at 2026-12-24T08:00 --collected-by ward-1 --container edta_tube --volume-ml 2
uv run veinline --db service.db --actor lab-1 custody accept SMP-2 --at 2026-12-24T11:00 --clotted # exit 1
uv run veinline --db service.db custody rejected # exit 1
uv run veinline --db service.db custody retention-due --at 2026-12-25T11:00
uv run veinline --db service.db --actor lab-1 custody dispose SMP-2 --method incineration --at 2026-12-25T11:00
uv run veinline --db service.db custody rejected
```
