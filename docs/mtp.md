# Massive transfusion protocol

When a patient is bleeding faster than crossmatched blood can follow,
the massive transfusion protocol (MTP) issues balanced packs of red
cells, plasma, and platelets against pre-agreed criteria instead of
one component at a time. Veinline judges activation criteria, records
activations and pack issues with their final accounting, and reports
cumulative ratio compliance as exact fractions. Patients are opaque
references only, never names. Answers that meet activation criteria,
miss a lab target, or fall outside the compliant ratio band exit `1`
with the payload still printed; unusable input exits `2`.

## Activation criteria

Two exact rules, either of which meets criteria:

- **ABC score at least 2** — one point each for a penetrating
  mechanism, systolic blood pressure at or below 90 mmHg, heart rate
  at or above 120/min, and a positive FAST examination.
- **Shock index at least 1** — heart rate divided by systolic
  pressure, kept as an exact fraction, so a blunt-injury patient with
  a low ABC score is not missed while their physiology deteriorates.

`mtp assess` is a read: it judges the facts and records nothing.
Meeting criteria recommends activation; it never activates by itself.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db mtp assess --patient PAT-1 --mechanism penetrating --sbp 80 --hr 130 --fast-positive # exit 1
uv run veinline --db service.db mtp assess --patient PAT-2 --mechanism blunt --sbp 120 --hr 70
```

The first patient scores ABC 4/4 with shock index 13/8, so the answer
exits `1` and names both rules that fired. The second scores 0 and
exits `0`. Activating below criteria is allowed only with a recorded
`--override-reason`, because no score sees the patient; the override
is stored on the activation and in the audit trail. One patient may
have only one active activation at a time.

```bash
uv run veinline --db service.db --actor nurse-1 mtp activate --id MTP-1 --patient PAT-1 --mechanism penetrating --sbp 80 --hr 130 --fast-positive --at 2026-12-24T09:30
```

## Protocol packs and adjuncts

One pack is exactly balanced 1:1:1 — 6 red-cell units, 6 plasma
units, and 1 apheresis platelet dose. A dose carries roughly six
pooled platelet units, so ratio maths counts it as six
unit-equivalents; counting the dose as one would report 6:6:1 for
the very pack designed to be balanced. Every pack is composed
identically, and pack numbers are sequential per activation.

Adjuncts ride on the pack schedule: a calcium adjunct with the first
pack and again after every four red-cell units (citrate in stored
components chelates ionised calcium), and a fibrinogen assessment
before the second pack and every pack after. The activation answer
carries the first pack's plan and adjuncts; `mtp summary` carries
the next pack's.

`mtp pack` defaults to the standard pack, fully transfused. Record
only the exceptions: an unstated transfused count is issued minus
returned minus wasted, so every item is accounted for. Per component,
transfused + returned + wasted may not exceed issued; any remainder
is reported as unaccounted, never silently assumed transfused.

```bash
uv run veinline --db service.db --actor nurse-1 mtp pack MTP-1 --at 2026-12-24T09:35
uv run veinline --db service.db --actor nurse-1 mtp pack MTP-1 --rbc-returned 2 --plasma-wasted 1 --at 2026-12-24T09:50
uv run veinline --db service.db mtp summary MTP-1
```

After two packs the summary reports 10 red cells, 11 plasma, and 2
platelet doses transfused: plasma ratio exactly 11/10, platelet
ratio 6/5, wastage 1/26 of issued items, returns 1/13, three
calcium doses due so far in the schedule (with the first pack and
after the fourth and eighth red cells), and one fibrinogen
assessment due.

## Ratio compliance

Compliance is judged on what was transfused, not issued — a returned
plasma unit never reached the patient. The target is the pack's
exact 1:1:1; the compliant band is 1/2 to 2 for both plasma:red
cells and platelet-equivalents:red cells, so half or double the
balanced amount still counts as balanced care while a red-cells-only
resuscitation does not. `mtp pack` and `mtp summary` exit `1` with
the payload when cumulative ratios are noncompliant, including
before any pack has issued, when there is no ratio to call compliant.

## Lab-guided targets

An intra-protocol panel may ride on `mtp assess` or
`mtp deactivate`, supplied whole or not at all. Each line is where
the named component or adjunct falls due; sitting exactly on a line
meets the target.

| Measure            | Target          | Below/above calls for |
| ------------------ | --------------- | --------------------- |
| Haemoglobin        | at least 70 g/L | red cells             |
| Platelets          | at least 50 x10^9/L | platelets         |
| Fibrinogen         | at least 1.5 g/L | fibrinogen           |
| INR                | at most 1.5     | plasma                |
| Ionised calcium    | at least 1.1 mmol/L | calcium           |

```bash
uv run veinline --db service.db mtp assess --patient PAT-1 --mechanism blunt --sbp 110 --hr 95 --hb 65 --platelets 40 --fibrinogen 1.2 --inr 1.8 --ionised-calcium 0.9 # exit 1
```

Every missed target is named with its action, and decimal values are
exact fractions, so a fibrinogen of exactly 1.5 g/L cannot drift
either side of its line through binary rounding.

## Deactivation

Standing the protocol down needs the bleeding controlled, systolic
pressure back to at least 100 mmHg, heart rate below 110/min, shock
index below 0.9, and — when a panel is supplied — every lab target
met. Deactivating before recovery is allowed only with a recorded
`--override-reason`; otherwise the refusal lists every unmet reason.
No further packs may issue against a deactivated activation, but the
patient may be activated again under a new identifier if bleeding
restarts.

```bash
uv run veinline --db service.db --actor nurse-1 mtp deactivate MTP-1 --sbp 115 --hr 88 --bleeding-controlled --hb 82 --platelets 76 --fibrinogen 2.1 --inr 1.2 --ionised-calcium 1.15 --at 2026-12-24T11:30
uv run veinline --db service.db mtp summary MTP-1
```
