# External quality assessment: schemes, distributions, z-scores

External quality assessment (EQA, proficiency testing) checks the
laboratory against the outside world: a provider enrols the service
in a scheme for a discipline (`blood_grouping`,
`infectious_screening`, `haematology`, `coagulation`,
`component_quality`) and periodically issues a distribution of blind
samples. The laboratory measures each sample as it would a patient
sample and submits its participant result before the closing date;
only afterwards does the provider reveal each sample's assigned
value and the standard deviation for proficiency assessment.

A distribution moves `planned -> open -> submitted -> evaluated ->
closed`, and may be `cancelled` only before submission. Samples are
added while planned or open and always start blind; assigned values
are recorded with `sample-assign` once results are submitted, never
silently re-assigned. Submission needs at least one sample and one
result, evaluation needs every sample assigned, and closing needs
every questionable or unsatisfactory result linked into the quality
system (below). A late participant result may still be recorded
after submission or evaluation, and is scored immediately.

Scoring is exact, as in internal QC: assigned values, SDs, and
results are decimals (never binary floats) and

    z = (participant result - assigned value) / assigned SD

is the exact fraction those decimals define, printed beside a
decimal rounded to six places. A result on a band edge is decided
by arithmetic: exactly |z| = 2 is satisfactory and exactly |z| = 3
is questionable.

| Band | Trigger |
| ---- | ------- |
| `satisfactory` | \|z\| <= 2 |
| `questionable` | 2 < \|z\| <= 3 |
| `unsatisfactory` | \|z\| > 3 |

`performance --participant LAB-1` summarises a participant
cumulatively across distributions, overall and per analyte: band
counts, exact satisfactory rate, mean z, mean |z|, worst |z|, and
the latest band. Persistent poor performance is judged within one
analyte on the recent tail in reported order, and reported with its
reasons: the last two results both unsatisfactory
(`two_consecutive_unsatisfactory`), at least two unsatisfactory
among the last three (`unsatisfactory_two_of_last_three`), the last
three all questionable-or-worse on the same side of the assigned
value (`three_consecutive_poor_same_side`, a sustained bias), or at
least three questionable-or-worse among the last five
(`repeated_questionable_or_worse`). A poor streak a later
satisfactory result has broken is history in the counts, not a
current standing.

A questionable or unsatisfactory result is answered through the
quality system: `action-link` ties it to an existing nonconformance
and/or CAPA action, which own investigation and verified closure.
Only poor results can be linked, and a distribution cannot close
while a poor result is still unlinked; `performance` and
`distribution-show` name the unlinked poor results. Recording a
scored poor result, listing results that include one, assigning a
sample whose results score poor, evaluating or showing such a
distribution, and a performance summary containing a poor result
(or no scored result at all) all exit 1 with the full payload;
unusable input exits 2, and state conflicts or unknown identifiers
exit 1 with a stable error code, as everywhere else.

The walkthrough runs one haemoglobin round: two samples, one
result that will score z 4, evaluation, a nonconformance with a
corrective action linked to the poor result, and closure:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor quality-1 eqa scheme-add --id EQA-1 --name "Haematology EQA" --provider NEQAS --discipline haematology --distributions-per-year 6 --enrolled-on 2026-01-15
uv run veinline --db service.db --actor quality-1 eqa distribution-add --id DIST-1 --scheme EQA-1 --reference 2026/11 --issued-on 2026-12-01 --closes-on 2026-12-20
uv run veinline --db service.db --actor quality-1 eqa sample-add --id SMP-1 --distribution DIST-1 --analyte haemoglobin --unit g/L
uv run veinline --db service.db --actor quality-1 eqa sample-add --id SMP-2 --distribution DIST-1 --analyte haemoglobin --unit g/L
uv run veinline --db service.db --actor quality-1 eqa distribution-open DIST-1 --at 2026-12-02T08:00
uv run veinline --db service.db eqa schemes
uv run veinline --db service.db eqa samples DIST-1
uv run veinline --db service.db --actor tech-1 eqa result-record --id RES-1 --distribution DIST-1 --sample SMP-1 --participant LAB-1 --value 120 --method analyser-x --at 2026-12-10T08:00
uv run veinline --db service.db --actor tech-1 eqa result-record --id RES-2 --distribution DIST-1 --sample SMP-2 --participant LAB-1 --value 102.5 --method analyser-x --at 2026-12-10T08:05
uv run veinline --db service.db eqa distributions --on 2026-12-15
uv run veinline --db service.db --actor quality-1 eqa distribution-submit DIST-1 --at 2026-12-15T08:00
uv run veinline --db service.db --actor quality-1 eqa sample-assign SMP-1 --assigned-value 100 --assigned-sd 5 --at 2026-12-22T08:00 # exit 1
uv run veinline --db service.db --actor quality-1 eqa sample-assign SMP-2 --assigned-value 100 --assigned-sd 5 --at 2026-12-22T08:05
uv run veinline --db service.db --actor quality-1 eqa distribution-evaluate DIST-1 --at 2026-12-22T09:00 # exit 1
uv run veinline --db service.db eqa distribution-show DIST-1 # exit 1
uv run veinline --db service.db eqa results --participant LAB-1 # exit 1
uv run veinline --db service.db eqa performance --participant LAB-1 # exit 1
uv run veinline --db service.db --actor quality-1 quality raise --id NC-1 --area testing --severity major --description "EQA haemoglobin z 4" --reported-at 2026-12-22T10:00 --root-cause "pipette drift"
uv run veinline --db service.db --actor quality-1 quality investigate NC-1 --root-cause "pipette drift"
uv run veinline --db service.db --actor quality-1 quality capa-add --id CAPA-1 --nonconformance NC-1 --kind corrective --description "recalibrate pipette" --owner quality-1 --due 2027-01-15
uv run veinline --db service.db --actor quality-1 eqa action-link --id LINK-1 --result RES-1 --reason "z 4 investigated" --nonconformance NC-1 --capa CAPA-1
uv run veinline --db service.db eqa actions --result RES-1
uv run veinline --db service.db --actor quality-1 eqa distribution-close DIST-1 --at 2026-12-23T08:00
```
