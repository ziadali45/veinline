# Laboratory testing and release

A donation is released only when its full panel is confirmed
negative: ABO/Rh confirmation, antibody screen, and the mandatory
infection markers (HIV antigen/antibody and NAT, HBV surface antigen
and NAT, HCV antibody and NAT, syphilis). Results follow a
three-stage algorithm — `initial`, `repeat`, `confirmatory` — and a
reactive initial result can never be overwritten by a later negative
without the algorithm's repeat and confirmatory steps.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 test record DON-1 --code abo_rh_confirmation --stage initial --result negative --confirmed-group O- --performed-at 2026-12-20T12:00
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-20T12:05
uv run veinline --db service.db test panel DON-1 # exit 1
```

`test panel` lists every marker and every blocking reason, and exits
`1` while the donation is not releasable. The confirmed group must
match the donor's registered group; a mismatch blocks release and is
never auto-corrected. When the panel is complete,
`test release DON-1` releases the donation (and only then can its
components be released).

## Positives, antibodies, and lookback

A confirmed positive quarantines the donation, records any
identified antibody against the donor, and opens lookback cases for
the donor's prior donations so earlier components can be traced:

```bash
uv run veinline --db service.db test lookback list
uv run veinline --db service.db test antibodies D-1
uv run veinline --db service.db test summary
```

Lookback cases are resolved with `test lookback resolve` and a
recorded outcome; unresolved cases stay on the list. `test summary`
groups result and lookback counts over an optional `--from`/`--to`
window for quality reporting.
