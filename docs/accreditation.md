# Accreditation and standards compliance

Accreditation tracks the external standards the service is judged
against: a catalogue of standards and their clauses, the evidence
held for each clause, assessment cycles that judge every clause,
and the corrective actions nonconformities owe. It sits beside the
internal clinical audit cycles (`docs/audit-cycles.md`) and quality
CAPA records (`docs/quality.md`) without replacing either.

A standard names its accrediting body, version, effective date and
review due date. Each clause carries its reference in the standard
(`4.2.1`), the clause group it is scored under, and a requirement
level: `mandatory` clauses block readiness when their evidence is
missing or expired, while `recommended` and `advisory` gaps only
lower evidence coverage. Evidence records point at the controlled
document or record set itself and go stale on their expiry date
(the expiry day itself is still current); evidence with no expiry
stays current until superseded.

```bash
uv run veinline --db service.db --actor quality-lead accreditation standard-add --id STD-1 --title "Transfusion Service Standard" --body "National Accreditation Board" --version 2026.1 --effective 2026-01-01 --review-due 2028-12-31
uv run veinline --db service.db --actor quality-lead accreditation clause-add --id CL-1 --standard STD-1 --ref 4.1 --group governance --title "Quality manual" --level mandatory --requirement "A controlled quality manual shall be maintained."
uv run veinline --db service.db --actor quality-lead accreditation clause-add --id CL-2 --standard STD-1 --ref 4.2 --group governance --title "Document control" --level mandatory --requirement "Controlled documents shall be reviewed on schedule."
uv run veinline --db service.db --actor quality-lead accreditation clause-add --id CL-3 --standard STD-1 --ref 5.1 --group testing --title "External quality assessment" --level recommended --requirement "The laboratory should enrol in EQA schemes."
uv run veinline --db service.db --actor quality-lead accreditation evidence-add --id EV-1 --clause CL-1 --kind document --title "Quality manual" --reference "QM-001 v7" --collected-on 2026-06-01 --expires-on 2027-06-01
uv run veinline --db service.db --actor quality-lead accreditation evidence-add --id EV-2 --clause CL-2 --kind record --title "Document review log" --reference "DOC-LOG-2026" --collected-on 2026-06-01 --expires-on 2027-06-01
uv run veinline --db service.db accreditation standards
uv run veinline --db service.db accreditation clauses STD-1
uv run veinline --db service.db accreditation evidence --clause CL-1
uv run veinline --db service.db accreditation readiness STD-1 --on 2026-12-24
```

Readiness answers whether the standard would survive an assessor
arriving on a date: current evidence on every mandatory clause, no
open major finding from the latest assessment, and no overdue
corrective action. Blockers are named (`missing_evidence:4.2`,
`expired_evidence:4.1`, `open_major_finding:5.1`,
`overdue_action:CA-1`), coverage is an exact fraction, and the
command exits 1 with the full payload when the standard is not
ready. The recommended clause above has no evidence, so coverage
reads 2/3 while readiness still passes.

## Assessment cycles

A cycle is planned, started, and then judges each clause of its
standard exactly once: `conforming`, `observation` (an improvement
opportunity that still conforms), `minor` or `major`. Compliance
is an exact fraction per clause group, pooled over clauses for the
whole standard; `score` exits 1 while any major finding stands.

```bash
uv run veinline --db service.db --actor quality-lead accreditation assessment-add --id AS-1 --standard STD-1 --assessor assessor-1 --scheduled-on 2026-12-01
uv run veinline --db service.db --actor quality-lead accreditation assessment-start AS-1 --at 2026-12-01T09:00
uv run veinline --db service.db --actor assessor-1 accreditation assess AS-1 --id F-1 --clause CL-1 --outcome conforming --raised-on 2026-12-01 --evidence EV-1
uv run veinline --db service.db --actor assessor-1 accreditation assess AS-1 --id F-2 --clause CL-2 --outcome minor --raised-on 2026-12-01 --description "Two procedures past review date" --evidence EV-2
uv run veinline --db service.db --actor assessor-1 accreditation assess AS-1 --id F-3 --clause CL-3 --outcome major --raised-on 2026-12-01 --description "No EQA enrolment for grouping"
uv run veinline --db service.db accreditation findings AS-1
uv run veinline --db service.db accreditation score AS-1 # exit 1
```

The score here is 1/3 overall (governance 1/2, testing 0/1): the
observation-free conforming clause is the only pass, and the major
finding keeps the exit code at 1.

## Corrective actions and deadlines

Every nonconforming finding is answered by a corrective action
whose due date is fixed by severity, never typed in: major within
30 calendar days of the finding, minor within 90, observation
within 180. Actions follow the quality CAPA lifecycle (`planned`,
`in_progress`, `done`, `verified`); done meets the deadline, and a
major finding blocks readiness until its action is verified. A
cycle closes only when every clause was judged and every minor or
major finding carries an action.

```bash
uv run veinline --db service.db --actor quality-lead accreditation action-add --id CA-2 --finding F-2 --description "Review overdue procedures" --owner quality-lead
uv run veinline --db service.db --actor quality-lead accreditation action-add --id CA-3 --finding F-3 --description "Enrol in grouping EQA" --owner lab-lead
uv run veinline --db service.db accreditation actions --finding F-3
uv run veinline --db service.db accreditation overdue --on 2027-01-15 # exit 1
uv run veinline --db service.db accreditation readiness STD-1 --on 2027-01-15 # exit 1
uv run veinline --db service.db --actor lab-lead accreditation action-progress CA-3 --status done --at 2026-12-24T09:00
uv run veinline --db service.db --actor quality-lead accreditation action-progress CA-3 --status verified --at 2026-12-24T10:00
uv run veinline --db service.db --actor quality-lead accreditation assessment-close AS-1 --conclusion "Accredited with actions" --at 2026-12-24T11:00 # exit 1
uv run veinline --db service.db accreditation readiness STD-1 --on 2026-12-24
uv run veinline --db service.db accreditation summary --on 2026-12-24
```

The major action was due 2026-12-31 (raised 2026-12-01 plus 30
days), so on 2027-01-15 it reads 15 days overdue and readiness
names both the open major finding and the overdue action. Once
the action is done and verified, readiness passes again even
though the closed cycle's score still records the major finding.
`summary` reports the service-wide position across every
catalogued standard and exits 1 while any standard is not ready
or any action is overdue. Unusable input exits 2 with a stable
error code, as elsewhere.
