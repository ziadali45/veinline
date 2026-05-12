# Donor session site evaluation

`site-eval` judges whether a donor session site should be kept,
relocated, or dropped, from measured venue facts and its yield
history — never impressions. Five dimensions score as exact
fractions capped at one, so surplus in one dimension cannot buy
back a deficit in another beyond its own weight: access (weight
1/4, target travel minutes over actual), space (1/5, square metres
over required), power (1/5, available over required kilowatts,
halved when there is no backup supply able to carry the session),
parking (1/10, spaces over required), and population catchment
(1/4, catchment over target). The weighted overall and the weakest
dimension (ties broken by that published order) are exact, and the
payload carries every score and weight as a fraction.

The worked example is Riverside Hall: access 30/40 = 3/4, space
180/200 = 9/10, power 45/50 with backup = 9/10, parking 36/40 =
9/10, catchment 80000/100000 = 4/5, for an overall of exactly
67/80 with access weakest. Its history — 12 sessions, 720
attendees, 600 donations, 540 usable units, 900,000 minor spent —
gives 50 donations and 45 usable units per session, conversion
5/6, usable rate 9/10, yield 10/9 of the 45-per-session target,
and cost per donation of exactly 1,500 minor (5,000/3 per usable
unit, 75,000 per session), 15/16 of the 1,600 ceiling. At 48
sessions a year that projects to 2,400 donations and 3,600,000
minor a year; catchment penetration is 3/400, or 15/2 donations
per 1,000 catchment population.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor ops-1 site-eval evaluate --id SE-1 --site-id SITE-A --site-name "Riverside Hall" --access-minutes 40 --space-sqm 180 --required-space-sqm 200 --available-power-kw 45 --required-power-kw 50 --backup-power --parking-spaces 36 --required-parking-spaces 40 --catchment-population 80000 --target-catchment-population 100000 --donation-stations 10 --sessions-held 12 --attendees 720 --donations 600 --usable-units 540 --total-cost-minor 900000 --target-donations-per-session 45 --max-cost-per-donation-minor 1600 --at 2026-12-26T09:00
```

## Keep, relocate, or drop

The recommendation follows named reason codes, drop rules first.
Drop fires on any hard failure: `power_inadequate` or
`space_inadequate` (score under 1/2), `overall_score_low` (under
2/5), `no_donations`, `yield_below_half_target`, or
`cost_above_double_ceiling`. Relocate fires when the session works
but the venue does not: `overall_below_minimum` (under
`--min-overall-score`, default 3/5), `weakest_dimension_low`
(under 3/5), `yield_below_target`, or `cost_above_ceiling`. No
reasons means keep. Every triggered reason is listed, so a drop
site also shows the relocate reasons it tripped. A site with no
donations has no cost per donation — the payload says `null`, not
a fabricated zero — and drops on `no_donations`.

Depot Annex below is a trial site scoring 137/200 (access and
parking both 1/2) with 30 donations per session against the 45
target and 2,000 minor per donation over the ceiling: relocate,
on `weakest_dimension_low`, `yield_below_target`, and
`cost_above_ceiling`. Old Scout Hut scores 91/300 with power 1/5
and space 2/5, yield 10 per session, and 5,000 minor per donation:
drop, exiting `1` with the full payload.

```bash
uv run veinline --db service.db --actor ops-1 site-eval evaluate --id SE-2 --site-id SITE-B --site-name "Depot Annex" --kind trial --access-minutes 60 --space-sqm 160 --required-space-sqm 200 --available-power-kw 50 --required-power-kw 50 --backup-power --parking-spaces 20 --required-parking-spaces 40 --catchment-population 60000 --target-catchment-population 100000 --donation-stations 10 --sessions-held 4 --attendees 160 --donations 120 --usable-units 108 --total-cost-minor 240000 --target-donations-per-session 45 --max-cost-per-donation-minor 1600 --at 2026-12-26T10:00
uv run veinline --db service.db --actor ops-1 site-eval evaluate --id SE-3 --site-id SITE-D --site-name "Old Scout Hut" --access-minutes 90 --space-sqm 80 --required-space-sqm 200 --available-power-kw 20 --required-power-kw 50 --no-backup-power --parking-spaces 10 --required-parking-spaces 40 --catchment-population 30000 --target-catchment-population 100000 --donation-stations 10 --sessions-held 8 --attendees 160 --donations 80 --usable-units 64 --total-cost-minor 400000 --target-donations-per-session 45 --max-cost-per-donation-minor 1600 --at 2026-12-26T11:00 # exit 1
```

## Trial sessions

A `--kind trial` evaluation also earns a `trial_verdict`:
`adopt`, `extend_trial`, or `reject`. Unsafe power or space
rejects at once, however few sessions ran. Otherwise a trial
needs at least 3 sessions before it can be adopted, a
relocate-grade trial may extend only up to 6 sessions, and a
drop-grade trial is rejected. Depot Annex, relocate-grade after
4 sessions, is `extend_trial`; the same figures after 6 or more
sessions would reject. Established sites carry `null`.

## Ranking and summary

Sites are re-evaluated by recording a new evaluation, never by
editing one; `rank` and `summary` judge each site's latest
evaluation. Ranking puts keep before relocate before drop, then
higher overall score, higher donations per session, lower cost
per donation (none sorts last), then site id — and reports each
site's exact score gap to the leader. `summary` aggregates the
ranked page: keep/relocate/drop and trial counts, session,
attendee, donation, usable, and cost totals, exact cost per
donation and per usable unit, mean overall score, and best and
worst sites. Both exit `1` while a drop recommendation stands in
what they report; `summary SITE-A` answers for one site, and an
unknown site exits `1` with `site_not_found`. Malformed input —
an incoherent history such as donations over attendees, an
unknown kind, a missing `--actor` — exits `2` and stores nothing.
Every evaluation is audited with its actor.

```bash
uv run veinline --db service.db site-eval rank # exit 1
uv run veinline --db service.db site-eval summary # exit 1
uv run veinline --db service.db site-eval summary SITE-A
uv run veinline --db service.db site-eval summary --kind trial
```
