# Plasma for fractionation: pools, hold, shipment, yield, lookback

Plasma that is not transfused is manufactured into albumin,
immunoglobulin, and clotting-factor concentrates. **Recovered**
plasma is separated from a whole-blood donation; **source** plasma is
collected by plasma apheresis. The classes are never mixed in one
pool — different collection histories, labelling, and contracts — and
a platelet-apheresis or double-red-cell donation yields no
fractionation plasma here at all.

## What a unit must prove before it pools

- It is a quarantined, frozen, unthawed plasma unit, in date at
  assembly. Pooling consumes it: the unit becomes pooled material and
  can never be issued.
- It froze promptly: within 24 hours of collection (inclusive) it is
  `fresh_frozen`; within 72 hours (inclusive) it is accepted as
  `frozen`; later, or never frozen, it is refused.
- Every viral marker on its donation is confirmed negative — HIV
  antigen/antibody and NAT, HBV surface antigen and NAT, HCV antibody
  and NAT, and syphilis (plus malaria antibody when it was performed).
  Grouping and the antibody screen gate transfusion, not manufacture,
  so they do not gate a pool.

Assembly is exact: volumes are integer millilitres, the fill is a
fraction of the target, and a pool assembled short of its target is
recorded with its exact shortfall and exits 1 rather than pretending
to be full. An ineligible unit refuses the whole pool with every
reason itemised.

## The inventory hold and shipment

An assembled pool then sits out a 60-day inventory hold from its
youngest collection, so a donor who seroconverts shortly after
donating is caught by a later donation before the plasma leaves.
Shipping inside the hold ships nothing, prints the exact hold end,
and exits 1; the same shipment id may be retried once the hold lifts
(the end instant itself may ship). A shipment travels frozen at or
below −20 °C; warmer is refused outright, hold or no hold.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation assess D-1 --id A-1 --on 2026-12-01 --haemoglobin 140
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-01T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-01T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 component process DON-1-PLS1 --action freeze --at 2026-12-01T15:30
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_antigen_antibody --stage initial --result negative --performed-at 2026-12-01T16:00
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_surface_antigen --stage initial --result negative --performed-at 2026-12-01T16:01
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_nat --stage initial --result negative --performed-at 2026-12-01T16:02
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_antibody --stage initial --result negative --performed-at 2026-12-01T16:03
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_nat --stage initial --result negative --performed-at 2026-12-01T16:04
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-01T16:05
uv run veinline --db service.db --actor tech-1 test record DON-1 --code syphilis --stage initial --result negative --performed-at 2026-12-01T16:06
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-05-06 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 donation assess D-2 --id A-2 --on 2026-12-01 --haemoglobin 150
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-2 --donor D-2 --type whole_blood --volume-ml 450 --haemoglobin 150 --collected-at 2026-12-01T10:30
uv run veinline --db service.db --actor tech-1 component derive DON-2 --at 2026-12-01T12:00 --yield red_cells:260 --yield plasma:220
uv run veinline --db service.db --actor tech-1 component process DON-2-PLS1 --action freeze --at 2026-12-01T16:30
uv run veinline --db service.db --actor tech-1 test record DON-2 --code hiv_antigen_antibody --stage initial --result negative --performed-at 2026-12-01T17:00
uv run veinline --db service.db --actor tech-1 test record DON-2 --code hbv_surface_antigen --stage initial --result negative --performed-at 2026-12-01T17:01
uv run veinline --db service.db --actor tech-1 test record DON-2 --code hbv_nat --stage initial --result negative --performed-at 2026-12-01T17:02
uv run veinline --db service.db --actor tech-1 test record DON-2 --code hcv_antibody --stage initial --result negative --performed-at 2026-12-01T17:03
uv run veinline --db service.db --actor tech-1 test record DON-2 --code hcv_nat --stage initial --result negative --performed-at 2026-12-01T17:04
uv run veinline --db service.db --actor tech-1 test record DON-2 --code hiv_nat --stage initial --result negative --performed-at 2026-12-01T17:05
uv run veinline --db service.db --actor tech-1 test record DON-2 --code syphilis --stage initial --result negative --performed-at 2026-12-01T17:06
uv run veinline --db service.db --actor tech-1 fractionation pool --id POOL-1 --target-ml 440 --at 2026-12-11T09:30 DON-1-PLS1 DON-2-PLS1 # exit 1
uv run veinline --db service.db --actor tech-1 fractionation ship --id SHIP-1 --pool POOL-1 --fractionator "Fractionator Ltd" --celsius -25 --at 2027-01-29T09:30 # exit 1
uv run veinline --db service.db --actor tech-1 fractionation ship --id SHIP-1 --pool POOL-1 --fractionator "Fractionator Ltd" --celsius -25 --at 2027-01-30T10:30
```

The pool above met its 440 ml target exactly but assembled inside
the hold, so `pool` exited 1 with `inventory_hold`; the hold runs
from the younger collection (10:30 on 1 December), so shipping on
29 January was refused and shipping at the hold end on 30 January
succeeded.

## Yield tracking

The fractionator reports what each pool yielded, once per product.
Expected yield is an exact policy rate per litre (albumin 25 g,
immunoglobulin 9/2 g, factor VIII 200 IU, fibrinogen 2 g), recovery
is actual over expected as an exact fraction, and the band is 4/5 to
6/5 inclusive: below it the pool under-performed, above it product
appeared that the plasma cannot explain. Out-of-band yields are
recorded with their standing and exit 1. This pool's 440 ml expects
exactly 11 g of albumin, so 8.8 g is recovery exactly 4/5, in band.

```bash
uv run veinline --db service.db --actor tech-1 fractionation yield --id Y-1 --pool POOL-1 --product albumin --actual 8.8 --at 2027-03-01T09:30
uv run veinline --db service.db fractionation show POOL-1
uv run veinline --db service.db fractionation pools --status shipped
uv run veinline --db service.db fractionation summary --at 2027-03-01T09:30
```

## Lookback on a reactive pool

When a donor later tests reactive, every pool their plasma joined is
implicated whole — the product was manufactured from the mixture, so
every other member was exposed to the same batch. An assembled pool
is quarantined before it can ship; a shipped pool is recalled. The
case records the implicated volume and its exact fraction of the
pool, and re-running lookback returns the same case rather than
raising the alarm twice.

```bash
uv run veinline --db service.db --actor tech-1 fractionation lookback DON-1 --at 2027-03-02T09:30 # exit 1
uv run veinline --db service.db fractionation summary --at 2027-03-02T09:30 # exit 1
```

`summary` reports pools by standing, exact recovered and source
volumes, pools still held, assembled shortfalls, yield standings, and
lookback cases; it exits 1 while any pool is short, quarantined, or
recalled, or any yield landed out of band.
