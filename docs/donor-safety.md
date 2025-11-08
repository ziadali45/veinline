# Donor adverse-event surveillance

Donor safety is the haemovigilance return for harm to the donor,
distinct from the bedside reaction log and from recipient workups.
Every event is classified by a closed taxonomy, graded from cited
evidence by stated rules, chased through recorded follow-up
attempts, and counted against recorded donations as exact rates
per 10,000 donations — by type, by collection site, and by
first-time versus repeat donor. Rates are exact fractions (with a
rounded decimal beside them in JSON), never floats, so any figure
in the return can be recomputed by hand.

## Taxonomy

| Type | Category | Onset window | Chase due | Alert rate /10,000 |
| --- | --- | --- | --- | --- |
| `vasovagal` | systemic | 24 h | 2 days | 100 |
| `haematoma` | local | 7 days | 7 days | 50 |
| `nerve_injury` | local | 30 days | 14 days | 1 |
| `arterial_puncture` | local | 24 h | 3 days | 1/2 |
| `citrate_toxicity` | systemic | 6 h | 1 day | 200 |
| `allergic` | systemic | 24 h | 3 days | 10 |
| `thrombophlebitis` | local | 14 days | 7 days | 5 |
| `air_embolism` | systemic | 1 h | 1 day | 1/10 |
| `other` | other | 7 days | 7 days | 50 |

The onset window is the latest onset after needle insertion still
compatible with the type; onset outside it downgrades imputability.
Citrate toxicity only arises from apheresis return, so a citrate
report linked to a whole-blood donation is refused, and its alert
rate is read against apheresis activity rather than all donations.
A type whose exact period rate exceeds its alert rate is named in
the summary's `alert_types`.

## Reporting an event

Severity is derived, never typed in: grade 1 settled on site,
grade 2 treatment/syncope/prolonged recovery, grade 3
hospitalisation or persistent deficit, grade 4 life-threatening
intervention, grade 5 death. Grade 3+ is severe and the report
exits `1` with the payload still printed. Imputability is derived
the same way: proving evidence inside the onset window (nerve
conduction for nerve injury, pulsatile flow or imaging for arterial
puncture, imaging for haematoma) is `definite`, strong evidence
(witnessed onset, calcium response for citrate) is `probable`, a
possible rival cause (`--alternative-cause possible`) downgrades one
step, a confirmed alternative diagnosis or onset outside the window
is `unlikely`/`excluded`, and timing alone is `possible`.

Evidence codes are a closed set: `observed_on_site`,
`loss_of_consciousness`, `fall_injury`, `medical_treatment`,
`hospitalisation`, `prolonged_recovery`, `persistent_deficit`,
`life_threatening_intervention`, `death`, `imaging_confirmed`,
`nerve_conduction_abnormal`, `pulsatile_flow_observed`,
`calcium_response`, `symptoms_resolved_on_site`,
`alternative_diagnosis_confirmed`. Risk factors are closed too and
scoped to the types they can drive — `young_donor`, `low_weight`,
`low_blood_volume`, `prior_vasovagal`, `anxiety`, `fasting`,
`sleep_deprivation` for vasovagal; `needle_repositioning`,
`difficult_venepuncture`, `small_veins` for local events;
`anticoagulant_use` for haematoma/arterial puncture;
`high_citrate_rate`, `low_calcium`, `long_apheresis` for citrate;
`first_time_donation` and `high_volume_collection` more broadly. A
factor that does not apply to the type exits `2`.

Linking `--donation` derives the site from the donation's session
and first-time/repeat from the donor's history at that donation; a
report claiming a different site is refused. Without a donation
(a reaction at an attempted donation), state `--site` and
`--experience` explicitly.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 session add --id S-1 --site "Cairo centre" --date 2026-12-20 --starts-at 2026-12-20T09:00 --ends-at 2026-12-20T17:00 --capacity 40 --lead nurse-1
uv run veinline --db service.db --actor nurse-1 session open S-1
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30 --session S-1
uv run veinline --db service.db --actor nurse-1 donor-safety report --id EV-1 --donor D-1 --donation DON-1 --type vasovagal --occurred-at 2026-12-20T09:45 --reported-at 2026-12-20T11:00 --onset-minutes 5 --symptoms "felt faint, sat down" --evidence observed_on_site --risk-factor young_donor --risk-factor first_time_donation
uv run veinline --db service.db --actor nurse-1 donor-safety report --id EV-2 --donor D-1 --donation DON-1 --type nerve_injury --occurred-at 2026-12-21T09:30 --reported-at 2026-12-21T12:00 --onset-minutes 1440 --symptoms "shooting pain and numbness" --evidence persistent_deficit --evidence nerve_conduction_abnormal --risk-factor needle_repositioning # exit 1
```

## Follow-up chase

Severe events are chased the next day; others by the taxonomy
table. Each attempt records method (`phone`, `text`, `email`,
`letter`, `in_person`) and outcome (`resolved`, `improving`,
`unchanged`, `worsened`, `referred`, `unreachable`, `declined`).
`resolved` and `declined` complete the chase and carry no next
date; every other outcome must name `--next-due-at`. A `worsened`
or `referred` outcome, or a chase still overdue after the attempt,
exits `1`. Recording an attempt on a completed chase is refused.

```bash
uv run veinline --db service.db --actor nurse-1 donor-safety followup --id FU-1 --event EV-1 --method phone --outcome unreachable --at 2026-12-22T10:00 --next-due-at 2026-12-23T10:00
uv run veinline --db service.db --actor nurse-1 donor-safety followup --id FU-2 --event EV-1 --method phone --outcome resolved --at 2026-12-23T09:00
uv run veinline --db service.db donor-safety events --site "Cairo centre" # exit 1
```

`donor-safety events` lists events (filter by `--donor`, `--type`,
`--site`) and exits `1` when the list contains a severe event, so a
severe-event watch is scriptable.

## Period summary

`donor-safety summary --from --to` (both dates inclusive) counts
events by occurrence and donations by collection in the same
window. Denominators use the same classification as the event
snapshots: site from the donation's session (`unassigned` when a
donation has no session) and first-time when the donor had no
earlier donation. A slice with events but no donations reports no
rate rather than zero — that is a recording gap, not a perfect
record. The summary also reports risk-factor shares (exact
fractions of events and of severe events; donations carry no risk
factors, so no per-donation factor rate is claimed), follow-up
completion and on-time share with exact mean days to completion,
overdue and severe event ids, alert types, a calendar-month trend
(exact least-squares slope; `rising`/`falling` only when the slope
moves the rate by at least a quarter of its mean per month), and a
comparison against the equal-length prior period (a signal needs
both a rate at least half again the prior rate and at least five
current events). It exits `1` when the period holds a severe event
or an overdue chase.

```bash
uv run veinline --db service.db donor-safety summary --from 2026-12-01 --to 2026-12-31 --at 2026-12-30T09:00 # exit 1
uv run veinline --db service.db donor-safety summary --from 2026-11-01 --to 2026-11-30 --at 2026-12-30T09:00
```
