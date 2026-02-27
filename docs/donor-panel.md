# Typed donor panel: coverage targets, retention, search readiness

Phenotyping records what one donor lacks and the rare-donor
registry lists who is unusual. The typed panel is the managed
roster between them: extensively typed donors kept numerous and
active enough that an antigen-negative search usually succeeds
from the roster alone. Membership is the only stored fact — who
joined, when, and how extensively they were typed at joining.
Coverage, retention, and readiness are derived live from the
current phenotype snapshot, deferral state, and real donation
history, so a corrected typing or a fresh deferral moves the
reports immediately. (Typing has no history table, so a past
`--on` date still judges today's snapshot; enrolment and donation
dates are honoured as of that day.)

Enrolment needs a recorded phenotype typed for at least 8 of the
16 panel antigens and no permanent deferral; a shallower typing
would pad the roster without adding search depth. Enrolling is
audited with the typing depth frozen on the membership row.

The walkthrough types two donors for the whole panel between
them, every antigen negative on at least one of them:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-07-11 --sex male --weight-kg 82
uv run veinline --db service.db --actor tech-1 phenotype record D-1 --negative C --negative c --negative E --negative e --negative K --negative k --negative Fya --negative Fyb --positive Jka --positive Jkb --positive S --positive s --positive M --positive N --positive Lea --positive Leb --tested-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 phenotype record D-2 --positive C --positive c --positive E --positive e --positive K --positive k --positive Fya --positive Fyb --negative Jka --negative Jkb --negative S --negative s --negative M --negative N --negative Lea --negative Leb --tested-at 2026-12-20T10:15
uv run veinline --db service.db --actor nurse-1 donor-panel enrol D-1 --on 2026-12-21
uv run veinline --db service.db --actor nurse-1 donor-panel enrol D-2 --on 2026-12-21
uv run veinline --db service.db donor-panel coverage --on 2026-12-24 --panel-size-target 2 --negative-target 1
```

## Coverage and recruitment need

`donor-panel coverage` reports, per antigen, how many panel
donors are typed and how many are typed negative, as exact
fractions: typed share of the panel, negative share of those
typed (the observed yield), and negative share of the panel. An
antigen meets target when its negative count reaches
`--negative-target` (default 10) and its typed share reaches
`--typed-share-percent` (default 90); the panel itself must reach
`--panel-size-target` (default 200). Untyped is never negative.

Each shortfall carries a recruitment need: the exact ceiling of
shortfall over observed yield, i.e. how many donors must be typed
to expect the missing negatives at the panel's own rate. One
recruit typed for the whole panel can close several gaps, so the
panel need is the largest single requirement (or the size gap),
never their sum. An antigen with no observed negative has no
yield to divide by: its need is null and the report carries
`targeted_recruitment_required` instead of a fabricated volume.
Below target, the full payload still prints and the exit code is
`1`:

```bash
uv run veinline --db service.db donor-panel coverage --on 2026-12-24 # exit 1
```

## Retention, activity, and search readiness

`donor-panel summary` judges roster health over the activity
window (`--window-days`, default 365). Activity is the exact
share of members who donated inside the window; retention is the
share still the panel's donors — recruitable (no permanent or
current deferral) and not lapsed, where a member who joined
inside the window counts as retained before their first panel
donation. The summary also carries donations per member, mean
typed and negative antigens, mean days since last donation,
extensively typed (12+ antigens) and rare member counts, and the
blood-group mix, every rate an exact fraction and null on an
empty panel rather than a division by zero.

Search readiness weights four attainments, each capped at one:
antigen depth (mean per-antigen negative count against target)
at one half, panel size at one fifth, and activity and retention
against `--activity-percent` (default 50) and
`--retention-percent` (default 90) at 3/20 each. At or above
`--readiness-percent` (default 80) the band is `ready`; from
3/5 it is `watch`, below that `not_ready`. The two new members
above are retained but not yet active, scoring exactly 17/20
against small targets; against the standing targets the same
panel is far below and exits `1`:

```bash
uv run veinline --db service.db donor-panel summary --on 2026-12-24 --panel-size-target 2 --negative-target 1 --activity-percent 1 --retention-percent 1
uv run veinline --db service.db donor-panel summary --on 2026-12-24 # exit 1
```

A donor typed too shallowly cannot enrol, however willing:

```bash
uv run veinline --db service.db --actor nurse-1 donor add --id D-3 --name "Cid Example" --blood-group B+ --date-of-birth 1995-03-03 --sex male --weight-kg 90
uv run veinline --db service.db --actor tech-1 phenotype record D-3 --negative K --positive C --tested-at 2026-12-20T11:00
uv run veinline --db service.db --actor nurse-1 donor-panel enrol D-3 --on 2026-12-21 # exit 1
```
