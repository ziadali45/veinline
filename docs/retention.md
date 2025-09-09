# Donor retention and lapse analysis

The `retention` commands judge every donor as of one date from
their recorded history: donations and derived components up to that
date, temporary deferral episodes and whether the donor returned
after each, the standing deferral flags, recruitment opt-out, and a
recorded travel-distance band where one exists.

## Lifecycle states

- `new` — never donated, or one donation within the last 365 days.
- `regular` — at least two donations, the latest within 365 days.
- `lapsed` — last donation 366 to 1824 days ago.
- `retired` — last donation at least 1825 days ago, permanently
  deferred, or past the maximum donation age of 65. Retired donors
  are never reactivation targets.

Register three donors and give two of them a history. D-1 gave in
2024 and 2025 with a temporary deferral between, D-2 gave recently,
and D-3 has never given:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group O- --date-of-birth 1988-09-14 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 donor add --id D-3 --name "Cid Example" --blood-group A+ --date-of-birth 1995-01-30 --sex female --weight-kg 61
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2024-06-01T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2024-06-01T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor nurse-1 donation defer D-1 --id DEF-1 --kind temporary --until 2024-10-01 --reason "recent travel" --on 2024-07-01
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-2 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2025-06-01T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-2 --at 2025-06-01T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-3 --donor D-2 --type whole_blood --volume-ml 450 --haemoglobin 150 --collected-at 2026-11-01T09:30
```

## Cohort retention curves

`cohorts` groups donors by first-donation quarter (or `--grain
year`) and reports exact-fraction retention at 182, 365, 730, and
1095 days: of the donors whose horizon has fully elapsed, how many
gave again after their first donation inside that horizon. A young
cohort is never marked down for time it has not had; an immature
horizon reports `n/a`. The same answer carries lifecycle state
counts, lifetime donation/component totals, and the exact return
rate after ended temporary deferrals, with the median days to
return:

```bash
uv run veinline --db service.db retention cohorts --as-of 2026-12-24
uv run veinline --db service.db retention cohorts --as-of 2026-12-24 --grain year
```

## Lapse risk score

`at-risk` ranks non-retired donors at or above `--min-score`
(default 50), worst first, and exits 1 with the full payload when
anyone is at risk. The score is an exact integer sum of four
published factors, so every point can be explained to the donor
team:

| Factor | Points |
| --- | --- |
| Recency (days since last donation) | 0 up to 84, 10 to 182, 20 to 365, 30 to 730, 38 to 1824, 40 beyond; never donated 25 |
| Frequency (lifetime donations) | 25 for none, 20 for one, 14 for two, 8 for three or four, 4 for five to nine, 0 for ten or more |
| Deferral history | 0, 8, 14, or 20 for none, one, two, or three-plus deferrals, less 5 if the donor ever returned after one |
| Distance band | near 0, moderate 6, far 12, unknown 7 |

Scores band as low (under 25), moderate (25-49), high (50-74), and
critical (75-100). Each at-risk row also carries lifetime value:
donations, components, exact components-per-donation and
donations-per-year fractions, and a tier (emerging, established,
milestone, champion). Here D-3 (never donated) and D-1 (lapsed)
are at risk, so the command exits 1:

```bash
uv run veinline --db service.db retention at-risk --as-of 2026-12-24 # exit 1
uv run veinline --db service.db retention at-risk --as-of 2026-12-24 --min-score 99
```

## Reactivation campaigns

`reactivate` is the audited mutation. It targets only lapsed
donors at or above the score floor, ranked by score, then longest
quiet, then donor id. Opted-out, currently or permanently
deferred, under-age, and retired donors are never targeted, and a
run with nobody targetable refuses with `no_reactivation_targets`
(exit 1) instead of creating an empty campaign. Each target
freezes a retention snapshot — factor points beside the score —
so the choice stays explainable after histories move on.

Travel distance has no donor-record field, so a band is recorded
explicitly with `--distance DONOR:BAND` (`near`, `moderate`, or
`far`); bands supplied to a campaign are recorded first, audited,
used in that campaign's scoring, and kept for later reports. D-1
travels far, which lifts the score from 54 to 59:

```bash
uv run veinline --db service.db --actor nurse-1 retention reactivate --id RC-1 --name "Winter return" --as-of 2026-12-24 --distance D-1:far --at 2026-12-24T10:00
uv run veinline --db service.db retention at-risk --as-of 2026-12-24 # exit 1
```

Unusable input — an unknown grain or band, a malformed
`--distance`, a score outside 0-100, a missing `--actor` — exits 2
with a stable error code. Add the global `--json` flag for
machine-readable output; fractions travel as exact
`{"fraction": "3/2", "numerator": 3, "denominator": 2}` payloads
with a rounded decimal alongside.
