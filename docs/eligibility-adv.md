# Advanced donor eligibility

`donor assess` checks age, weight, haemoglobin, and donation
intervals, and `screening` runs the broad deferral questionnaire.
`eligibility` is the deeper bench for a medical reviewer: a
named-medication database, malaria travel risk by region and length
of stay, tattoo/piercing setting, pregnancy and breastfeeding
intervals by outcome, cardiovascular criteria, and an individual
risk assessment (IRA) questionnaire with exact scoring. Every window
is a whole number of days from a named anchor date; a dated finding
bars donation strictly before `anchor + days`, and the donor may be
reassessed on that date itself. Durations are this service's
conservative policy defaults, held in catalogues in code; each
recorded assessment keeps the catalogue version it was judged under.

## Medication database

`eligibility medications` lists the twenty named drugs with their
category, washout days from the last dose, and whether the window
bars platelet donation only (`--category` filters). Windows run from
1 day (heparin, ibuprofen) through 30 days (isotretinoin,
finasteride), 180 days (dutasteride), and 1095 days (acitretin);
etretinate and pituitary growth hormone defer permanently. On
`assess`, `--medication CODE:YYYY-MM-DD` gives the last dose and
`CODE:still-taking` an open-ended finding whose washout has not
started. Antiplatelet drugs (clopidogrel and prasugrel 14 days,
ticagrelor 7, aspirin 3, ibuprofen 1) only bar donation with
`--platelets`.

## Travel and malaria risk

`--travel REGION:RETURN:NIGHTS[:fever][:prophylaxis-incomplete]` is
repeatable. Deferral after return depends on the region's malaria
risk and the stay band (under a week, a week to four weeks, one to
six months, over six months): high-risk regions (for example
`west_africa`, `amazon_basin`) defer 90/90/180/1095 days, moderate
(`south_asia`, `central_america`) 30/30/90/365, low
(`middle_east_rural`) 0/0/30/90, and no-risk regions never defer.
Fever after return raises the window to at least 365 days; an
incomplete prophylaxis course adds 28 days.

## Body art, pregnancy, breastfeeding

`--tattoo`, `--piercing`, and `--permanent-makeup` take
`YYYY-MM-DD:licensed|unlicensed` (piercing also accepts `:mucosal`).
A licensed sterile setting carries no deferral; an unlicensed or
unknown setting, and any mucosal piercing, defer 120 days.

`--pregnant` and `--breastfeeding` are open-ended findings reviewed
in 28 days. `--delivered YYYY-MM-DD:vaginal|caesarean` defers 182
days, `--weaned YYYY-MM-DD` defers 28 days after breastfeeding
ended (both run concurrently; the later governs), and
`--pregnancy-ended YYYY-MM-DD:WEEKS` defers 28 days under 12 weeks'
gestation, 90 days at 12–23 weeks, and 182 days at 24 weeks or
more.

## Cardiovascular criteria

`--systolic`/`--diastolic` (both or neither) accept 90–180 /
50–100 mmHg; outside that is an open-ended medical-review finding,
and 200/120 or above is flagged severe. `--pulse` accepts 50–100
bpm, or 40–100 with `--athlete`. `--cardio-history CODE` is
repeatable: myocardial infarction, stroke, heart failure, angina,
and severe valve disease defer permanently; cardiac surgery and
pacemaker implant defer 182 days and coronary stent 365 days from
`--cardio-event`; recent chest pain or syncope defer 28 days;
uncontrolled hypertension and arrhythmia under investigation are
open-ended review findings.

## Individual risk assessment

`--ira CODE` records each yes-answer; weights are exact points
(new partner 10, multiple partners 15, anal sex without a condom
25, chemsex 20, sex for money or drugs 30, recent STI 30, partner
living with HIV 40, injecting drug use 50, and three more at
10–25), summing to a score out of 280 with its exact fraction.
Bands: 0–9 standard, 10–29 enhanced testing (still eligible),
30–59 defer 90 days, 60+ defer 182 days, both from
`--last-exposure`. A recent STI or a partner living with HIV floors
the deferral at 90 days whatever the band, and injecting drug use
defers permanently. A deferring score without a last-exposure date
is refused rather than anchored to today.

## Decision and summary

Findings never stop at the first failure. The decision is
`eligible`, `deferred_temporary` (earliest eligible date is the
latest window's end), `review_required` (an open-ended finding;
reassess in 28 days or when dated windows clear, whichever is
later), or `deferred_permanent` (no date, however short the rest).
`assess` records the assessment with actor and audit and exits `1`
with the full payload unless eligible. `eligibility summary
--on DATE` reports standing as of a date by each donor's latest
assessment — eligible/deferred/permanent/review counts, the exact
eligible fraction, reassessments due, and upcoming dates — exiting
`1` while any donor's latest assessment defers them. Unusable
input (unknown drug, region, or IRA code; contradictory answers;
implausible vitals) exits `2` with a stable error code and writes
nothing.

## Walkthrough

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db eligibility medications --category anticoagulant
uv run veinline --db service.db --actor nurse-1 eligibility assess D-1 --id EA-1 --on 2026-12-24 --systolic 120 --diastolic 80 --pulse 64 --ira new_partner_3m
uv run veinline --db service.db --actor nurse-1 eligibility assess D-1 --id EA-2 --on 2026-12-24 --medication isotretinoin:2026-12-01 --travel west_africa:2026-12-20:14 # exit 1
uv run veinline --db service.db --json eligibility summary --on 2026-12-24 # exit 1
```

`assess` is an audited mutation requiring `--actor` (and the
operator role when a registry exists); `medications` and `summary`
are reads.
