# Remote blood fridge issue

`remote-issue` runs a satellite blood fridge -- theatre, emergency
department, a distant ward -- that holds a small par stock of red
cells and issues from it by electronic crossmatch only. Stocked
groups are O-, O+, A- and A+, with default par levels 4, 6, 2 and 6
(each overridable per snapshot). Every `issue` records the fridge
stock snapshot it was judged against -- par counts, temperatures,
monitoring, wastage -- together with the electronic-crossmatch
facts, audited in one transaction, so the evidence never moves when
stock later does. Par standing is exact per group: shortfall,
surplus, and fill rate as a fraction; a fridge is `critical` when
O- is empty or total fill is under half of par, `below_par` when any
group is under par, and `at_par` otherwise. A surplus group never
offsets another group's shortfall.

The theatre fridge below is exactly at par (18/18, fill 1). Issuing
2 A+ units to an A+ patient allocates exact group first, leaves
16 units, and orders 2 back to par as a routine 24-hour
replenishment; at an expected use of 3/2 units a day, cover falls
from exactly 12 days to 32/3 days. Wastage is 4 of 100 received,
1/25, under the one-in-twenty threshold.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor ops-1 remote-issue issue --id RI-1 --fridge-id FRIDGE-THEATRE --site-name "Theatre fridge" --patient-ref PAT-1 --patient-group A+ --units-requested 2 --expiring-within-48h 1 --units-received 100 --expired-wasted 2 --temperature-wasted 1 --damaged-wasted 1 --expected-daily-use 3/2 --sample-age-minutes 600 --shortest-unit-expiry-hours 96 --antibody-screen-negative --patient-group-confirmed --alarm-acknowledged --at 2026-12-26T09:00
```

## Allocation and electronic eligibility

Allocation takes the patient's exact group first, then compatible
substitutes -- Rh-matched before Rh-negative, non-O before O -- and
holds O- back from an Rh-positive patient unless
`--emergency-override` is recorded, because O- is the group every
patient can receive; the units held back are reported as
`o_neg_reserved_units`, never silently spent. An Rh-negative patient
may take O- without an override. Within a group the fridge issues
first-expiry-first-out. A shortfall is reported, not hidden.

Electronic issue is refused, with every reason listed, when stock is
quarantined, the antibody screen is not negative, the patient group
is unconfirmed (two concordant determinations are required), a
historical antibody is on record, the sample is 4,320 minutes
(72 hours) old or older -- the expiry instant itself is too late --
the shortest-dated unit has no shelf life left, or compatible stock
is insufficient. Emergency override lifts only O- preservation; it
never lifts a screen, history, sample, or quarantine refusal. The
third command below is refused on `sample_expired` alone and exits
`1` with the full payload.

## Temperature, quarantine, and replenishment

Temperatures are exact fractions against the 2-6 C storage band,
bounds included. Any reading outside the band is an excursion, with
direction and maximum deviation reported exactly. Quarantine --
stock must not be issued -- fires on a severe temperature (below
1 C or above 10 C), more than 30 minutes out of band in total, an
excursion alarm nobody acknowledged, or monitoring completeness
under 19/20 of expected readings. A short, acknowledged, fully
monitored excursion alerts without quarantining: the emergency
department fridge below has no O- (critical, below par) and a
10-minute excursion to 6.5 C, deviation exactly 1/2, so it exits
`1` while its issue remains eligible.

Replenishment restores each group to par from its post-issue
remaining. It is urgent (due within 4 hours) when O- is empty after
issue, fill after issue is under half of par, or stock is
quarantined; routine (24 hours) on any other trigger -- below par,
expiry risk (more than a quarter of remaining stock expiring within
48 hours), wastage above one in twenty received, or a monitoring
gap -- and `none` when surplus covers the issue. Wastage shares by
cause (expired, temperature, damaged) are exact fractions of units
wasted; with no receipts the rate is `null`, not a fabricated zero.

```bash
uv run veinline --db service.db --actor ops-1 remote-issue issue --id RI-2 --fridge-id FRIDGE-ED --site-name "ED fridge" --patient-ref PAT-2 --patient-group A+ --units-requested 2 --o-neg-on-hand 0 --units-received 100 --expired-wasted 2 --temperature-wasted 1 --damaged-wasted 1 --current-temperature 6.5 --max-temperature 6.5 --minutes-out-of-band 10 --longest-excursion-minutes 10 --sample-age-minutes 600 --shortest-unit-expiry-hours 96 --antibody-screen-negative --patient-group-confirmed --alarm-acknowledged --at 2026-12-26T10:00 # exit 1
uv run veinline --db service.db --actor ops-1 remote-issue issue --id RI-3 --fridge-id FRIDGE-THEATRE --site-name "Theatre fridge" --patient-ref PAT-3 --patient-group A+ --units-requested 2 --units-received 100 --expired-wasted 2 --temperature-wasted 1 --damaged-wasted 1 --sample-age-minutes 4320 --shortest-unit-expiry-hours 96 --antibody-screen-negative --patient-group-confirmed --alarm-acknowledged --at 2026-12-26T11:00 # exit 1
```

## Stock and summary

`stock` and `summary` are reads over each fridge's latest snapshot.
`stock` lists every fridge, or one fridge by id (an unknown fridge
exits `1` with `fridge_not_found`); `summary` aggregates the latest
standings -- below-par, critical, excursion, quarantine, and urgent
fridges, exact total fill, replenishment units, and wastage over
latest snapshots only, so receipts are never double-counted -- with
eligible and ineligible counts over every recorded issue. Both exit
`1` while a below-par, excursion, or quarantine standing is in what
they report. Below, total fill is 32/36 = 8/9, wastage 8/200 = 1/25,
and 2 of 3 issues were eligible. Malformed input -- an unknown
group, an incoherent snapshot such as wasted units over receipts, a
missing `--actor` -- exits `2` and stores nothing.

```bash
uv run veinline --db service.db remote-issue stock # exit 1
uv run veinline --db service.db remote-issue stock FRIDGE-THEATRE
uv run veinline --db service.db remote-issue summary # exit 1
```
