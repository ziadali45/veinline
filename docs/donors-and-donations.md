# Donors, sessions, and donations

Every mutation needs `--actor`; the actor is written to the audit
trail with the change. Dates are ISO (`YYYY-MM-DD`), datetimes ISO
(`YYYY-MM-DDTHH:MM`, naive values read as UTC).

## Register and assess a donor

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db donor show D-1
uv run veinline --db service.db donor assess D-1 --on 2026-12-20 --haemoglobin 140
uv run veinline --db service.db --actor nurse-1 donation assess D-1 --id A-1 --on 2026-12-20 --haemoglobin 140
uv run veinline --db service.db donation assessments D-1
```

`donor assess` is a read-only eligibility question. `donation assess`
records the assessment (and any resulting deferral) permanently.
Ineligible answers carry stable reason codes and a reassess date;
they are never silently overridden.

## Deferrals

```bash
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-01-15 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 donation defer D-2 --id DEF-1 --kind temporary --until 2027-01-19 --reason "recent travel" --on 2026-12-20
uv run veinline --db service.db donation deferrals D-2
uv run veinline --db service.db --actor nurse-1 donation lift-deferral DEF-1 --on 2026-12-21
```

A temporary deferral needs `--until`; a permanent one must not have
it. Lifting records who lifted it and when — the original deferral
stays in the history.

## Sessions and collection

Plan a session, open it, collect against it, then close it. A
donation can also be collected without a session (omit `--session`).

```bash
uv run veinline --db service.db --actor nurse-1 session add --id S-1 --site "North Hall" --date 2026-12-20 --starts-at 2026-12-20T09:00 --ends-at 2026-12-20T17:00 --capacity 40 --lead nurse-1
uv run veinline --db service.db --actor nurse-1 session open S-1
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30 --session S-1
uv run veinline --db service.db session summary S-1
uv run veinline --db service.db --actor nurse-1 session close S-1
uv run veinline --db service.db donation show DON-1
uv run veinline --db service.db donation history D-1
uv run veinline --db service.db donation totals --from 2026-12-01 --to 2026-12-31
```

Collection refuses deferred donors, full sessions, closed sessions,
and future collection times. The donation starts `collected`, moves
to `quarantined` while testing runs, and is `released` only through
the laboratory panel (see `testing-and-release.md`) or `discarded`
with a recorded reason:

```bash
uv run veinline --db service.db --actor tech-1 donation quarantine DON-1
uv run veinline --db service.db donation label-check DON-1-A8
```

`label-check` validates the printed bag label (donation id plus
check character) before a bag is accepted anywhere downstream.

## Reactions

```bash
uv run veinline --db service.db --actor nurse-1 reaction add --id R-1 --donor D-1 --donation DON-1 --type vasovagal --severity mild --occurred-at 2026-12-20T10:05 --symptoms "felt faint" --follow-up
uv run veinline --db service.db reaction follow-ups  # exit 1
uv run veinline --db service.db --actor nurse-1 reaction resolve R-1 --resolved-at 2026-12-21T09:00 --follow-up-notes recovered
uv run veinline --db service.db reaction list --donor D-1
```

Severe reactions require follow-up; the follow-up list is the work
queue until each reaction is resolved.
