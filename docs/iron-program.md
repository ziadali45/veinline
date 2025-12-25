# Donor iron programme

Ferritin advice alone does not rebuild iron stores; a managed course
does. The iron programme enrols donors whose stores are deficient or
borderline — or adequate-but-low while donating frequently — on iron
tablets for a fixed course, dispenses exact 28-day packs, tracks
adherence as an exact fraction, evaluates the ferritin response, and
measures whether deferrals actually fall, all at exact minor-unit
cost. A non-adherent answer exits `1` with the payload still printed.

## Enrolment criteria

| Baseline ferritin | Donations last year | Enrols? |
| ----------------- | ------------------- | ------- |
| Deficient or borderline | any | yes |
| Adequate but low (within 20 ng/mL of the adequate line) | 3 or more | yes |
| Adequate, not low, or donation infrequent | — | no |
| High | any | never — investigate instead |

Thresholds are the sex-specific ferritin lines in `docs/ferritin.md`.
An ineligible enrolment is refused (exit `2`, code
`iron_program_not_eligible`), and one donor's courses never overlap.
Preparation, dose, and duration default to the standing plan for the
baseline status — ferrous sulfate 65 mg daily for 90 days when
deficient, alternate-day (3 doses a week) for 60 days when
borderline — and any of them can be overridden at enrolment. Tablet
and programme costs are required, exact minor units captured at
enrolment, so later price moves never rewrite a finished course.

Ada is borderline at 25 ng/mL, so she enrols on the alternate-day
plan: 26 tablets over 60 days, planned cost 2500 + 26 × 15 = 2890
minor units.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 ferritin record --id FER-1 --donor D-1 --ferritin 25 --assayed-on 2026-10-26 # exit 1
uv run veinline --db service.db --actor nurse-1 iron-program enrol --id IP-1 --donor D-1 --ferritin 25 --enrolled-on 2026-10-26 --tablet-cost-minor 15 --programme-cost-minor 2500
```

## Dispensing schedule and adherence

Doses spread evenly inside each 7-day block anchored to enrolment:
3 a week lands on offsets 0, 2, 4, daily on every offset. Tablets
leave in 28-day packs holding exactly the doses due in those 28
days — for Ada, packs of 12, 12, and 2 due 2026-10-26, 2026-11-23,
and 2026-12-21 — so a donor who takes every dose runs out the day
the next pack is due. Dispensing past the scheduled total, or
reporting more doses taken than tablets ever dispensed, is refused.

Each dispensing records doses taken since the previous visit.
Adherence is taken over doses due as of the date, an exact fraction
with its exact percent; it is judged only once at least 7 doses are
due (before that, `insufficient_data`), and under 80% — exactly
4/5 — is non-adherent. Ada took 10 of the 13 doses due by her
second pack, 10/13, so that visit exits `1`:

```bash
uv run veinline --db service.db --actor nurse-1 iron-program dispense --id DSP-1 --enrolment IP-1 --tablets 12 --dispensed-on 2026-10-26
uv run veinline --db service.db --actor nurse-1 iron-program dispense --id DSP-2 --enrolment IP-1 --tablets 12 --taken 10 --dispensed-on 2026-11-23 # exit 1
uv run veinline --db service.db iron-program summary IP-1 --on 2026-11-23 # exit 1
```

By the last pack she has taken 24 of 26 due, 12/13, and is adherent
again; cost incurred is the full planned 2890 minor units.

```bash
uv run veinline --db service.db --actor nurse-1 iron-program dispense --id DSP-3 --enrolment IP-1 --tablets 2 --taken 14 --dispensed-on 2026-12-21
uv run veinline --db service.db --actor nurse-1 ferritin record --id FER-2 --donor D-1 --ferritin 45 --assayed-on 2026-12-24
uv run veinline --db service.db iron-program summary IP-1 --on 2026-12-24
uv run veinline --db service.db iron-program summary --on 2026-12-24
```

## Ferritin response, effectiveness, and cost

The latest ferritin result after enrolment is judged against the
baseline: adequate is `recovered`, high is `overshoot_high`, still
at risk with a rise of at least 10 ng/mL is `partial_response`, any
fall is `worsened`, and the rest is `non_response`. Ada rose exactly
20 ng/mL to adequate, so she recovered, at exactly 600/59 ng/mL per
30 days over the 59 days between enrolment and assay.

Effectiveness compares deferral rates between the 365 days before
enrolment and enrolment to the summary date, from recorded donor
assessments: presentations, ineligible presentations as deferrals,
exact baseline and follow-up rates, absolute and relative reduction,
and deferrals avoided — the exact expectation gap, fractional
because it is an expectation, negative when deferrals rose. A window
with no presentations has no rate, and the summary says so instead
of inventing zero. The programme summary pools every course and
adds exact cost per donor, cost per responder (recovered or partial
response), and cost per deferral avoided in minor units; a
non-positive outcome count has no cost per outcome.

Exit codes: `0` answered and adherent (or too early to judge), `1`
non-adherent — payload included — or an unknown enrolment, `2`
unusable input such as an ineligible donor, a future date, or a
missing `--actor`.
