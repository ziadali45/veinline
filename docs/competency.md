# Staff training and competency

Competency records who may do what, and until when. A **definition**
names an assessable skill in one area (`collection`, `testing`,
`components`, `inventory`, `dispatch`, or `clinical`), how it is
assessed (`observation`, `examination`, `simulation`, or
`portfolio`), and how many months (1–60) a competent assessment
stays valid. A **staff record** links a person to the operator name
their work is audited under — one record per operator name, because
that name is how an authorisation check ties competency to the actor
on a mutation. **Training** ledgers the teaching; an **assessment**
ledgers an assessor's verdict (`competent` or `not-yet`) with the
evidence it rests on. Nobody assesses themselves, and an assessment
with no earlier training on record is refused: assessment confirms
teaching, it does not replace it.

Standing is derived, never stored as a flag. The latest assessment
on or before the date in question decides: assessed on 31 January
with one month's validity, renewal falls due on 28 February (29th in
a leap year — calendar months, clamped at month end). The due date
is the last day the assessment still counts; the day after, the
holder is `expired` until reassessed. Inside the warning window
(`--within-days`, default 30) a holder reads `due_soon` but stays
current. Trained but never assessed is `awaiting_assessment`; never
trained is `untrained`.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor quality-1 competency define --id COMP-TEST --title "Group and screen bench work" --area testing --method observation --validity-months 1
uv run veinline --db service.db --actor quality-1 competency define --id COMP-QC --title "Analyser QC" --area testing --method examination --validity-months 12
uv run veinline --db service.db --actor quality-1 competency staff-add --id STF-1 --operator tech-1 --name "Tess Technician" --job-title "biomedical scientist"
uv run veinline --db service.db competency check tech-1 --area testing --on 2026-02-01 # exit 1
uv run veinline --db service.db --actor lead-1 competency train --id TRN-1 --staff STF-1 --competency COMP-TEST --on 2026-01-10 --trainer lead-1
uv run veinline --db service.db --actor lead-1 competency train --id TRN-2 --staff STF-1 --competency COMP-QC --on 2026-01-12 --trainer lead-1
uv run veinline --db service.db --actor lead-1 competency assess --id ASM-1 --staff STF-1 --competency COMP-TEST --on 2026-01-31 --assessor lead-1 --outcome competent --evidence "observed three group-and-screen runs"
```

## Authorisation check

Definitions in an area are its requirements: `competency check`
answers authorised only when the operator is currently competent in
**every** definition in that area. One of two is not enough, an
unknown or inactive staff record authorises nobody, and an area
with no definitions authorises nobody either — silence is not
consent. The payload names each blocking competency, for example
`expired:COMP-TEST`. The check prints in full and exits `1` on a
negative answer, so a rota script can gate on the exit code alone.

```bash
uv run veinline --db service.db competency check tech-1 --area testing --on 2026-02-01 # exit 1
uv run veinline --db service.db --actor lead-1 competency assess --id ASM-2 --staff STF-1 --competency COMP-QC --on 2026-02-02 --assessor lead-1 --outcome competent --evidence "QC exam 2026-02, pass"
uv run veinline --db service.db competency check tech-1 --area testing --on 2026-02-28
uv run veinline --db service.db competency check tech-1 --area testing --on 2026-03-01 # exit 1
```

The check only reports. It does not change what any other command
allows, and role enforcement (`docs/backup-and-roles.md`) is
unchanged: registering definitions gates nothing by itself. The
enforcement hook is ready in code —
`CompetencyStore.require_competent(actor, area)` refuses with exit
`1` and code `not_competent` — for the day the service decides
competency should gate mutations in an area; until then the query
API (`check_actor`) and this command are the surface.

## Matrix and renewal chase

`competency matrix` is the staff-by-competency grid on a date, with
status counts and per-area current/total counts (`--area` limits
it). `competency overdue` lists what to chase, worst first: expired
holders, then `not-yet` verdicts, then people awaiting a first
assessment, then renewals due inside the warning window. Untrained
cells are never chased, so defining a new competency does not put
the whole service on the overdue list overnight. While anything is
listed, `overdue` exits `1`.

```bash
uv run veinline --db service.db competency matrix --on 2026-02-20 --within-days 30
uv run veinline --db service.db competency overdue --on 2026-03-01 # exit 1
uv run veinline --db service.db --actor lead-1 competency train --id TRN-3 --staff STF-1 --competency COMP-TEST --on 2026-03-02 --trainer lead-1 --notes "refresher after lapse"
uv run veinline --db service.db --actor lead-1 competency assess --id ASM-3 --staff STF-1 --competency COMP-TEST --on 2026-03-03 --assessor lead-1 --outcome competent --evidence "observed two runs, no prompts"
uv run veinline --db service.db competency check tech-1 --area testing --on 2026-03-03
uv run veinline --db service.db competency overdue --on 2026-03-03 --within-days 0
```

Every mutation requires `--actor` and writes its audit row in the
same transaction as the change. Unusable input — an unknown area,
method, or outcome, a malformed date, validity outside 1–60 months
— exits `2` with a stable error code; a referenced staff member or
competency that does not exist exits `1`.
