# Targeted donor recall campaigns

`recall-campaign` recalls lapsed donors of one exact blood group who
are typed negative for every required antigen and whose last donation
falls inside a lapsed window. Segment selection counts every donor
once, under the first exclusion reason in a published order — opted
out, deferred, wrong group, antigen mismatch, never donated, too
recent, too lapsed — and selected donors order most-lapsed first, so
selected plus exclusions always equals the number considered. The
channel mix must account for the whole segment exactly, contact by
contact across sms, email, phone, and letter, and its planned cost in
minor units must fit the budget before launch; a mix that is one
contact short, or one minor unit over budget, is refused with exit
`2` and nothing stored.

The worked example: 1000 O- donors, K- and Fya-negative, lapsed
180–720 days, targeting 80 usable units over 14 days at a booking
capacity of 40 per day. The mix sms 400 @ 5, email 300 @ 2, phone
200 @ 50, letter 100 @ 80 minor plans exactly 20,600 minor against a
30,000 budget, with exact channel shares 2/5, 3/10, 1/5, 1/10. The
required pace is 80/14 = 40/7 usable units per day, inside capacity,
so launch exits `0`; a campaign whose required pace exceeds its
daily booking capacity still launches and is audited, but exits `1`
with `pace_feasible: false` in the payload.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor ops-1 recall-campaign launch --id RC-1 --name "O-neg K-neg winter recall" --group O- --antigens K,Fya --lapsed-min-days 180 --lapsed-max-days 720 --segment-size 1000 --target-usable 80 --daily-capacity 40 --duration-days 14 --budget-minor 30000 --max-cost-per-usable-minor 500 --sms-contacts 400 --sms-cost-minor 5 --email-contacts 300 --email-cost-minor 2 --phone-contacts 200 --phone-cost-minor 50 --letter-contacts 100 --letter-cost-minor 80 --at 2026-12-26T09:00
```

## Daily outcomes, conversion, and cost

`record` adds one day's funnel — contacted, responses, bookings,
donations, usable units — plus actual spend in minor units. The
funnel only narrows: each stage is bounded by the one before, one
outcome per campaign day, no day past the duration, and cumulative
contacted can never exceed the segment. Day 1 below contacts 250,
with 75 responses, 50 bookings, 40 donations, and 36 usable units
for 6,000 minor spent. Conversion is exact at every stage: response
3/10, booking 2/3, donation 4/5, usable 9/10, overall 18/125 usable
per contacted donor. Cost per usable unit is exactly 500/3 minor
(24 per contact, 80 per response, 120 per booking, 150 per
donation), budget used is 1/5, and target progress is 9/20. The
projection extends the observed overall rate over the 750
uncontacted donors to 144 usable units; reaching the target needs
306 more contacts, or 2 more days at the current usable pace.
Recording while below target succeeds and exits `1` with the full
payload; the record that meets the target exits `0`.

Pacing compares bookings per elapsed day with daily capacity: 50
bookings on day 1 against capacity 40 is utilisation 5/4 and
headroom −10 per day, which fires the `capacity_overrun` stop rule
below. The remaining 44 units over 13 remaining days need exactly
44/13 usable per day.

```bash
uv run veinline --db service.db --actor ops-1 recall-campaign record RC-1 --id OUT-1 --day 1 --contacted 250 --responses 75 --bookings 50 --donations 40 --usable 36 --spend-minor 6000 --at 2026-12-26T18:00 # exit 1
uv run veinline --db service.db --json recall-campaign summary RC-1 # exit 1
uv run veinline --db service.db recall-campaign summary --group O- # exit 1
```

## Stop rules

Every assessment names its stop reasons, so halting is explainable:
`target_met`, `budget_exhausted` (spend reaches budget below
target), `response_below_floor` (response rate under
`--min-response-rate`, default 1/5, armed only once a quarter of the
segment has been contacted so one quiet day cannot kill a campaign),
`cost_per_usable_above_ceiling`, `capacity_overrun`,
`segment_exhausted`, and `duration_elapsed`. `should_stop` is true
when any reason stands. Campaigns and outcomes are immutable once
recorded and every write is audited with its actor; a changed plan
is a new campaign. `summary` without an id aggregates the listed
campaigns — totals, weighted overall rate and cost per usable unit,
below-target and stopped counts, and the worst-progress campaign —
and exits `1` while any listed campaign is below target. An unknown
campaign id exits `1` with `campaign_not_found`; malformed input
exits `2`.
