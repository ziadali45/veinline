# Consumables and equipment: lots, FEFO issue, calibration

Reagents and consumables — antisera, screening kits, collection
bags, filters — are stocked by manufacturer lot. Each lot records
its item type, lot number, expiry date, on-hand quantity, and the
storage band its label demands (`ambient`, `refrigerated`, or
`frozen`). A lot is `in_stock`, `quarantined` pending quality
checks, `exhausted`, or `expired`; the expiry date itself is the
last usable day. An already-expired delivery is refused at receipt,
and a lot number may be held only once per item type.

Every quantity change is a movement in a ledger — `receive`,
`issue`, `waste`, `adjust` — with the actor and, for waste and
stocktake adjustments, a written reason. Issue supplies a planned
or open collection session and picks lots first-expiry-first-out
(FEFO) across issuable stock, splitting across lots when needed.
Quarantined and expired lots never issue: when only expired stock
could cover an issue it is refused with `expired_lot_cannot_issue`
(exit 1), so the operator disposes of the dead lot through `waste`
instead of issuing it. Receiving may also set the item type's par
level, the issuable quantity to hold before reordering;
`low-stock` compares issuable stock (quarantined and expired lots
excluded) against par and exits 1 while anything is short.

The walkthrough receives two bag lots against a par level of 25,
issues 15 bags FEFO to a session (the short-dated lot empties
first), writes off torn stock, corrects a count, and finds the
shelf below par:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor tech-1 session add --id S-1 --site "North Hall" --date 2026-12-24 --starts-at 2026-12-24T09:00 --ends-at 2026-12-24T17:00 --capacity 40 --lead tech-1
uv run veinline --db service.db --actor tech-1 consumables receive --id LOT-1 --item-type bag --lot-number BAG-2026-114 --expiry 2027-01-31 --quantity 10 --storage-band ambient --par-level 25 --reason "delivery note 114" --at 2026-12-20T08:00
uv run veinline --db service.db --actor tech-1 consumables receive --id LOT-2 --item-type bag --lot-number BAG-2026-121 --expiry 2027-06-30 --quantity 20 --storage-band ambient --at 2026-12-20T08:05
uv run veinline --db service.db --actor tech-1 consumables receive --id LOT-3 --item-type antisera --lot-number AS-88 --expiry 2027-03-31 --quantity 6 --storage-band refrigerated --quarantined --at 2026-12-20T08:10
uv run veinline --db service.db consumables lots --on 2026-12-24
uv run veinline --db service.db --actor tech-1 consumables issue --item-type bag --quantity 15 --session S-1 --at 2026-12-24T09:30
uv run veinline --db service.db --actor tech-1 consumables waste LOT-2 --quantity 2 --reason "torn packaging" --at 2026-12-24T10:00
uv run veinline --db service.db --actor tech-1 consumables adjust LOT-2 --delta -1 --reason "stocktake" --at 2026-12-24T11:00
uv run veinline --db service.db consumables low-stock --on 2026-12-24 # exit 1
```

Equipment — centrifuges, fridges, freezers, analysers — is
registered by serial number (unique across kinds) with its
location, a maintenance due date, and, for centrifuges and
analysers whose readings are calibration claims, a calibration
due date. A `calibrate` or `maintain` visit records its outcome
and next due date: a pass advances that due date and returns
quarantined equipment to service, while a fail quarantines it in
`maintenance` status and leaves the due dates standing, so
`equipment overdue` keeps chasing it (exit 1 while anything is
past due; due today is not overdue, and retired equipment is
never chased).

```bash
uv run veinline --db service.db --actor tech-1 equipment add --id EQ-1 --kind centrifuge --serial CF-8841 --location "Lab 2" --calibration-due 2026-12-20 --maintenance-due 2027-01-15
uv run veinline --db service.db --actor tech-1 equipment add --id EQ-2 --kind fridge --serial FR-1 --location Store --maintenance-due 2027-02-01
uv run veinline --db service.db equipment list
uv run veinline --db service.db equipment overdue --on 2026-12-24 # exit 1
uv run veinline --db service.db --actor tech-1 equipment calibrate EQ-1 --outcome pass --next-due 2027-06-30 --at 2026-12-24T10:00 --notes "within spec"
uv run veinline --db service.db --actor tech-1 equipment maintain EQ-2 --outcome fail --next-due 2027-01-08 --at 2026-12-24T11:00 --notes "door seal perished"
uv run veinline --db service.db equipment list --status maintenance
uv run veinline --db service.db equipment overdue --on 2026-12-24
```
