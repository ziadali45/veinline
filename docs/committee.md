# Hospital transfusion committee: cadence, KPI pack, actions

The hospital transfusion committee is the governance loop over
transfusion practice at one hospital. It meets on a fixed calendar
cadence (1, 2, 3 or 6 months), works a standing agenda, reviews an
exact KPI pack for a closed period, and owns the actions it raises
until they close with evidence. A sitting below quorum is recorded
faithfully but raises no actions: decisions need a quorate meeting.

The walkthrough records a quarterly meeting reviewing October to
December, raises one action, finds it overdue in March, and closes
it.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 hospital add --id H-1 --name "North General" --contact lab@north
uv run veinline --db service.db --actor nurse-1 committee meet add --id HTC-1 --hospital H-1 --held-on 2027-01-15 --cadence-months 3 --chair "Dr Example" --attendees 8 --quorum 5 --agenda kpi_pack --agenda wastage_review --agenda incidents --agenda audit_actions --agenda policy_review --period-start 2026-10-01 --period-end 2026-12-31 --issued-units 200 --wasted-units 6 --crossmatched-units 240 --transfused-units 160 --transfusion-episodes 100 --single-unit-episodes 70
uv run veinline --db service.db --actor nurse-1 committee action add --id ACT-1 --meeting HTC-1 --title "Cut red-cell wastage" --owner lab-manager --priority high --due-on 2027-02-15
uv run veinline --db service.db committee summary --hospital H-1 --on 2027-03-01 # exit 1
uv run veinline --db service.db committee action list --hospital H-1 --on 2027-03-01 # exit 1
uv run veinline --db service.db --actor nurse-1 committee action close ACT-1 --closed-on 2027-03-02 --closure-note "Fridge audit done"
uv run veinline --db service.db committee summary --hospital H-1 --on 2027-03-03
uv run veinline --db service.db committee meet list --hospital H-1
```

## Cadence and agenda

The next sitting is due exactly `cadence-months` calendar months
after the last one, with the day clamped to the target month
(31 January plus one month is 28 February, or 29 in a leap year;
plus two months is 31 March, computed from the original date so
clamping never drifts). Cadence compliance is exact: sittings held
by the as-of date over the cadence slots anchored on the first
sitting, capped at one when extra sittings were held. A gap is
late when the next sitting fell after the previous sitting's
cadence date. Once the as-of date passes the next due date, the
summary reports `meeting_overdue` with the exact days overdue.

The standing agenda is `kpi_pack`, `wastage_review`, `incidents`,
`audit_actions` and `policy_review`. Extra items are welcome;
missing standing items lower the exact agenda completeness
fraction and are named in the payload (`agenda_incomplete`).

## KPI pack

Each meeting presents counts for a period that closed before it
sat. The indicators are exact fractions, with a null rate when a
denominator is zero, never a silent pass:

- wastage rate: wasted units over issued units; breach above 1/20
  (`wastage_above_ceiling`);
- crossmatch-to-transfusion (C/T) ratio: crossmatched units over
  transfused units; breach above 2 (`ct_ratio_above_ceiling`);
- single-unit rate: single-unit episodes over transfusion
  episodes; breach below 1/2 (`single_unit_below_floor`).

Counts must cohere: wasted cannot exceed issued, single-unit
episodes cannot exceed episodes, and episodes cannot exceed
transfused units. The summary judges the latest sitting's pack.

## Actions, ageing and escalation

An action opens on its meeting date unless `--opened-on` says
otherwise (never before the meeting sat), carries an owner and a
priority (`routine`, `high`, `critical`), and closes one-way with
a closure note. Ageing is exact days from opening; open actions
fall in 0-30, 31-60, 61-90 and over-90 day buckets. Overdue days
escalate by priority:

| priority | owner | chair | executive |
| --- | --- | --- | --- |
| routine | 1 day | 15 days | 31 days |
| high | 1 day | 8 days | 15 days |
| critical | — | 1 day | 8 days |

Closure rate is closed over opened actions as exact fractions,
judged as of the summary date: a closure after that date does not
rewrite the past. On-time closure rate counts closures on or
before their due date over all closures by then.

## Summary and exit codes

`committee summary --hospital H --on DATE` reports cadence, the
latest sitting's agenda and KPI pack, action counts, exact
closure rates, ageing buckets, escalation counts and every
overdue action with its age, overdue days and escalation level.
It exits `1` while anything needs attention (`no_meetings`,
`meeting_overdue`, `latest_meeting_not_quorate`,
`agenda_incomplete`, a KPI breach code, or `actions_overdue`),
printing the full payload either way. `committee action list`
likewise exits `1` while any listed action is overdue. Recording
a meeting or action and closing an action exit `0`; unusable
input is `2`, and state conflicts such as a duplicate meeting or
an action raised from a non-quorate sitting are `1`.
