# Clinical audit cycles

Clinical audit measures practice against a standard, acts on the
gap, and re-audits to check the change worked. A **topic** names the
standard — `indication_appropriateness`, `consent`,
`traceability_completeness`, `wastage`,
`crossmatch_to_transfusion_ratio`, or `other` — the criteria each
sampled case is judged on, and the compliance target. A **cycle**
samples cases from one period against that topic; a re-audit is a new
cycle pointing at its predecessor, never an edit of the old result.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor quality-1 audit topic-add --id TOP-CONSENT --kind consent --title "Consent recorded" --standard "Written consent before transfusion" --target-percent 90 --criterion consent_form --criterion indication_documented
uv run veinline --db service.db --actor quality-1 audit cycle-add --id CYC-2026-11 --topic TOP-CONSENT --period-start 2026-11-01 --period-end 2026-11-30 --sample-criteria "all red-cell transfusions" --target-sample-size 20 --lead auditor-1
uv run veinline --db service.db audit topics --kind consent
uv run veinline --db service.db audit cycles --topic TOP-CONSENT
```

`audit sample CYC-2026-11` lists the next unsampled transfusion
records in the period, oldest first, so the sample is reproducible
rather than cherry-picked (`--sample-source crossmatch_records`
samples crossmatches instead; `manual_cases` cycles have no record
list). Each sampled case carries an opaque `--case-ref` — never a
patient name — and one finding per criterion: `met`, `not_met`, or
`not_applicable`. Every criterion must be judged exactly once.

```bash
uv run veinline --db service.db audit sample CYC-2026-11
uv run veinline --db service.db --actor auditor-1 audit case-add CYC-2026-11 --id CASE-1 --case-ref REF-1 --finding consent_form=met --finding indication_documented=met --assessed-at 2026-12-01T09:30
uv run veinline --db service.db --actor auditor-1 audit case-add CYC-2026-11 --id CASE-2 --case-ref REF-2 --finding consent_form=not_met --finding indication_documented=not_applicable --assessed-at 2026-12-01T10:00
uv run veinline --db service.db --actor auditor-1 audit case-add CYC-2026-11 --id CASE-3 --case-ref REF-3 --finding consent_form=met --finding indication_documented=not_applicable --assessed-at 2026-12-01T10:30
```

## Analysis and action

`audit analyse` closes collection and reports compliance as exact
fractions, per criterion and pooled overall. Not-applicable findings
leave the denominator — they are neither passes nor failures — so the
three cases above give consent `2/3`, indication `1/1`, and overall
`3/4` against the `9/10` target. Below target the full report prints
and the command exits `1`.

A below-target cycle cannot close until an action plan exists.
`audit action-add` records what will change, its owner and due date,
and optionally the criterion it answers; `--capa CAPA-1` links the
quality CAPA action carrying the work (the nonconformance is derived
from it and checked for agreement). Adding the first action moves the
cycle to `action`; closing records the conclusion.

```bash
uv run veinline --db service.db --actor quality-1 audit analyse CYC-2026-11 --at 2026-12-02T09:30 # exit 1
uv run veinline --db service.db --actor quality-1 audit action-add CYC-2026-11 --id ACT-1 --description "consent prompt in the order set" --owner quality-1 --due 2027-01-31 --criterion consent_form
uv run veinline --db service.db --actor quality-1 audit close CYC-2026-11 --conclusion "consent gaps; prompt agreed" --at 2026-12-03T09:30
```

## Re-audit

The next cycle names `--previous`, samples its own period, and
`audit compare` reports the exact delta per criterion — which
criteria improved, which regressed — beside both cycles' compliance.
It also exits `1` while the current cycle is below target.

```bash
uv run veinline --db service.db --actor quality-1 audit cycle-add --id CYC-2026-12 --topic TOP-CONSENT --period-start 2026-12-01 --period-end 2026-12-31 --sample-criteria "all red-cell transfusions" --target-sample-size 20 --lead auditor-1 --previous CYC-2026-11
uv run veinline --db service.db --actor auditor-1 audit case-add CYC-2026-12 --id CASE-4 --case-ref REF-4 --finding consent_form=met --finding indication_documented=met --assessed-at 2027-01-05T09:30
uv run veinline --db service.db --actor quality-1 audit analyse CYC-2026-12 --at 2027-01-06T09:30
uv run veinline --db service.db audit compare CYC-2026-12
```

Cycles move `planned` → `collecting` → `analysing` → `action` →
`closed` (an on-target cycle may close straight from `analysing`);
cases only land while collecting, and a closed cycle never reopens.
Every mutation requires `--actor` and writes its audit row in the
same transaction. Unusable input — an unknown topic kind, a finding
that is not `criterion=outcome`, criteria left unjudged — exits `2`.
