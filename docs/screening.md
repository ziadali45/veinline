# Donor screening and deferral rules

The `screening` commands run the structured donor questionnaire and
judge it against a versioned rule catalogue (`2026.1`). Every answer
names what happened and the date it anchors to — return from a
malaria-risk region, last medication dose, tattoo, surgery, delivery,
recovery, vaccination, risk exposure — and each rule turns that anchor
into a deferral kind and a duration. The earliest eligible date is
computed as the latest temporary finding's date; it is never typed by
hand. A temporary rule bars donation strictly before
`anchor + duration`, so on that date itself the donor may be
reassessed.

Three answers are open-ended because no honest date exists yet:
currently pregnant, currently breastfeeding, and still taking a
deferred medication. They defer with no eligible date and a review
date 28 days after screening (or when the dated findings clear,
whichever is later), so the donor is re-screened rather than
forgotten. Permanent findings — injecting drug use, organ transplant
— dominate: one permanent finding means no earliest date and no
reassess date, however short the temporary findings beside it are.

Start a database, register a donor, and look at the questionnaire and
the catalogue behind it:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db screening questions
uv run veinline --db service.db screening rules
```

## Evaluating without recording

`evaluate` judges answers and records nothing. It exits `0` when
eligible and `1` when deferred, printing every finding with its rule
code, kind, and computed eligible date either way. Medication answers
are `CLASS:YYYY-MM-DD` for the last dose or `CLASS:current` while
still taking it, and repeat per class; surgery, illness, and
vaccination are `KIND:YYYY-MM-DD`; risk exposures repeat as
`KIND:YYYY-MM-DD`, with permanent kinds needing no date:

```bash
uv run veinline --db service.db screening evaluate --on 2026-12-24
uv run veinline --db service.db screening evaluate --on 2026-12-24 --malaria-returned-on 2026-10-01 --malaria-region Ghana --medication antibiotic:2026-12-20 --tattoo-on 2026-09-01 # exit 1
uv run veinline --db service.db screening evaluate --on 2026-12-24 --risk-exposure injecting_drug_use # exit 1
```

The second evaluation defers until 2026-12-30: malaria travel (90
days from return) and the tattoo (120 days) both clear then, later
than the antibiotic washout (7 days from the last dose). Add the
global `--json` flag for the findings payload, including
`earliest_eligible_on`, `reassess_on`, `permanent`, and the catalogue
version the answers were judged under.

## Recording a screening

`record` stores the answers exactly as given, the catalogue version,
and one row per finding, then derives a single deferral through the
same machinery as a manual deferral: dated findings defer until the
earliest eligible date, open-ended findings until the review date,
and a permanent finding records a permanent deferral. The derived
deferral is `<screening-id>-deferral` and its reason names the
screening and every rule code that fired. No second deferral is
stacked when the donor is already deferred at least as long, or
already permanently deferred. Recording a deferring screening still
records it; the exit code is `1` because the answer is negative:

```bash
uv run veinline --db service.db --actor nurse-1 screening record D-1 --id SCR-1 --on 2026-12-24 --tattoo-on 2026-09-01 --notes "intake form" # exit 1
uv run veinline --db service.db donation deferrals D-1
uv run veinline --db service.db screening history D-1
uv run veinline --db service.db --actor nurse-1 screening record D-1 --id SCR-2 --on 2027-01-05
uv run veinline --db service.db screening history D-1
```

`history` lists a donor's screenings in screened order with their
findings and derived deferral, paged with `--limit`/`--offset`.
Repeated medication or risk-exposure answers for one class or kind
merge to the most recent (still taking wins over a last dose), so a
form filled in twice never double-counts.

Unusable answers exit `2` with a stable code rather than being
silently corrected: a future anchor date
(`screening_date_in_future`), a malaria region with no return date
(`incomplete_malaria_answer`), currently pregnant with a delivery
date (`conflicting_pregnancy_answer`), a temporary risk exposure with
no date (`incomplete_risk_exposure_answer`), or an unknown medication
class. Screening reads (`questions`, `rules`, `evaluate`, `history`)
need no role; `record` is a mutation and follows the operator roles
in `docs/backup-and-roles.md`.
