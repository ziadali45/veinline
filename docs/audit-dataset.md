# National transfusion audit dataset: submissions and benchmarking

`audit-dataset` holds one aggregate return per site, indicator, and
period for a national transfusion audit. Each indicator has a fixed
case definition — what the numerator and denominator count, which
direction is better, and the smallest denominator worth judging:

| Indicator | Numerator / denominator | Better | Min. denominator |
| --- | --- | --- | --- |
| `appropriate_red_cell` | guideline-appropriate episodes / all red-cell episodes | higher | 30 |
| `single_unit_red_cell` | one unit then reassessment / all red-cell episodes | higher | 30 |
| `consent_documented` | consent or best-interests record / transfused patients | higher | 30 |
| `traceability_complete` | units with recorded final fate / units issued | higher | 50 |
| `preop_anaemia_screened` | screened elective patients / elective patients at blood-loss risk | higher | 30 |
| `appropriate_platelet` | guideline-appropriate episodes / all platelet episodes | higher | 20 |
| `component_wastage` | units wasted / units issued to the site | lower | 50 |

A return also reports, for each required dataset field, how many of
the eligible cases carried it: `case_ref` and `indication` (weight
3 each), `component_type`, `units_transfused`, `pre_transfusion_hb`,
`consent_recorded`, and `outcome_recorded` (weight 2), and
`transfused_at` (weight 1). Completeness is the weighted present
count over the weighted expected count as an exact fraction — losing
every indication costs three times losing every timestamp. Counts
that cannot all be true at once are refused (exit 2): numerator above
denominator, denominator plus exclusions not equalling eligible
cases, a field expected on other than every eligible case, or a
return submitted before its period ends. A possible but incomplete
return is stored and flagged instead: completeness below 19/20, a
denominator below the case definition's minimum (or zero), more than
a fifth of eligible cases excluded, or submission more than 90 days
after the period ends. `submit` and `validate` print the full verdict
and exit 1 while any issue stands. A site returns once per indicator
and period; a second return for the same cell is refused rather than
restating history.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor auditor-1 audit-dataset submit --id SUB-A --site SITE-A --period-start 2026-01-01 --period-end 2026-03-31 --indicator appropriate_red_cell --eligible 110 --excluded 10 --denominator 100 --numerator 80 --submitted-at 2026-04-15T09:00 --field case_ref=110 --field indication=110 --field component_type=110 --field units_transfused=110 --field pre_transfusion_hb=110 --field consent_recorded=110 --field outcome_recorded=110 --field transfused_at=110
uv run veinline --db service.db --actor auditor-1 audit-dataset submit --id SUB-B --site SITE-B --period-start 2026-01-01 --period-end 2026-03-31 --indicator appropriate_red_cell --eligible 110 --excluded 10 --denominator 100 --numerator 60 --submitted-at 2026-04-15T09:00 --field case_ref=110 --field indication=110 --field component_type=110 --field units_transfused=110 --field pre_transfusion_hb=110 --field consent_recorded=110 --field outcome_recorded=110 --field transfused_at=110
uv run veinline --db service.db --actor auditor-1 audit-dataset submit --id SUB-C --site SITE-C --period-start 2026-01-01 --period-end 2026-03-31 --indicator appropriate_red_cell --eligible 110 --excluded 10 --denominator 100 --numerator 90 --submitted-at 2026-04-15T09:00 --field case_ref=110 --field indication=110 --field component_type=110 --field units_transfused=110 --field pre_transfusion_hb=110 --field consent_recorded=110 --field outcome_recorded=110 --field transfused_at=110
uv run veinline --db service.db audit-dataset validate SUB-A
uv run veinline --db service.db audit-dataset benchmark SUB-A
uv run veinline --db service.db audit-dataset list --indicator appropriate_red_cell
```

`benchmark` compares a site with same-indicator, same-period peers
whose returns are complete enough to judge (completeness at least
19/20 and denominator at the minimum); ineligible peers are excluded
and counted in the payload as `excluded_peers`, never silently used
or dropped. The site itself is always in its peer set, so an
incomplete return still shows where it stands while flagging itself.
Rates, the pooled national rate (summed numerators over summed
denominators), quartiles, and percentile are exact fractions:
quartiles are nearest-rank observed rates with no interpolation, and
percentile is the midpoint convention — sites strictly below plus
half the sites tied, over all peers — so the best of four unique
rates sits at 7/8, not a flattering 1. Rank is competition ranking
in the indicator's good direction, 1 best, ties sharing.

Outlier flagging is a funnel plot in numbers. Around the pooled rate
`p`, at the site's denominator `n`, the standard error is
`sqrt(p(1-p)/n)` and the bands are `p ± 1.96·se` (95%, `alert`
outside) and `p ± 3.09·se` (99.8%, `outlier` outside). This is the
normal approximation to the binomial, documented as an
approximation: at small denominators or rates near 0 or 1 the bands
are indicative, which is one reason benchmarking requires the
minimum denominator. Limits are clamped to [0, 1], rounded outward
to six decimals so rounding alone never flags a site, and a rate
exactly on a limit is inside it. Both tails flag — an implausibly
good return is a data question too — but only the bad tail for the
indicator's direction is `adverse`. `benchmark` exits 1 for an
outlier or an incomplete return, and prints the full payload either
way. Below, SITE-D returns 10/100 with no indication recorded: the
submission and its benchmark both exit 1, and SITE-D is excluded
from SITE-A's peers while still benchmarking itself.

```bash
uv run veinline --db service.db --actor auditor-1 audit-dataset submit --id SUB-D --site SITE-D --period-start 2026-01-01 --period-end 2026-03-31 --indicator appropriate_red_cell --eligible 110 --excluded 10 --denominator 100 --numerator 10 --submitted-at 2026-04-15T09:00 --field case_ref=110 --field indication=0 --field component_type=110 --field units_transfused=110 --field pre_transfusion_hb=110 --field consent_recorded=110 --field outcome_recorded=110 --field transfused_at=110 # exit 1
uv run veinline --db service.db audit-dataset validate SUB-D # exit 1
uv run veinline --db service.db audit-dataset benchmark SUB-D # exit 1
uv run veinline --db service.db audit-dataset benchmark SUB-A
```
