# Donor infectious screening algorithm

`screening-algo` is the panel-level algorithm above per-test result
recording (`test`, see `docs/testing-and-release.md`): the mandatory
infectious panel, the repeat-reactive rule, discriminatory and
confirmatory pathways, NAT minipool deconvolution, the
release/hold/discard decision, window-period residual risk, and
screening yield. Recording an evaluation or a pool is audited and
needs `--actor`; it never moves the donation or its units, which stay
with the testing area. `summary` only reads.

## The panel

| Marker | Assay | Window days | Confirmatory pathway |
| ------ | ----- | ----------- | -------------------- |
| `hbsag` | serology | 38 | `hbsag_neutralisation` |
| `anti_hbc` | serology | 40 | `hbv_dna_discriminatory` |
| `anti_hcv` | serology | 66 | `hcv_rna_discriminatory` |
| `hiv_ag_ab` | serology | 15 | `hiv_differentiation_immunoassay` |
| `syphilis` | serology | 30 | `treponemal_particle_agglutination` |
| `nat_hbv` | NAT minipool of 16 | 20 | `individual_discriminatory_nat` |
| `nat_hcv` | NAT minipool of 16 | 7 | `individual_discriminatory_nat` |
| `nat_hiv` | NAT minipool of 16 | 9 | `individual_discriminatory_nat` |

Window days are the service's adopted policy constants in code, the
input to the residual-risk formula below.

## Repeat-reactive rule and release decision

A non-reactive initial result is final. An initially reactive marker
is repeated in duplicate: both repeats non-reactive resolves it as
non-reactive (`initially_reactive_resolved`), either repeat reactive
makes it repeat-reactive. A repeat-reactive donation is **discarded**
whatever confirmation later says; confirmation settles the donor --
deferral and lookback review on `confirmed_positive`, reinstatement
review on `confirmed_negative`, a follow-up sample while
indeterminate. An invalid initial holds for a repeat initial, and a
marker still awaiting repeats or missing from the panel holds the
donation: untested is not non-reactive. Discard outranks hold.
Impossible sequences (repeats after a non-reactive initial, a
confirmatory result before repeat-reactivity) are refused, exit 2.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-01-15 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 donor add --id D-3 --name "Cyd Example" --blood-group B+ --date-of-birth 1992-06-30 --sex female --weight-kg 74
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-2 --donor D-2 --type whole_blood --volume-ml 450 --haemoglobin 145 --collected-at 2026-12-20T10:00
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-3 --donor D-3 --type whole_blood --volume-ml 450 --haemoglobin 138 --collected-at 2026-12-20T10:30
uv run veinline --db service.db --actor tech-1 screening-algo evaluate DON-1 --id EV-1 --result hbsag:nonreactive --result anti_hbc:nonreactive --result anti_hcv:nonreactive --result hiv_ag_ab:nonreactive --result syphilis:nonreactive --result nat_hbv:nonreactive --result nat_hcv:nonreactive --result nat_hiv:nonreactive --incidence hbv=5,hcv=10,hiv=2,syphilis=20
uv run veinline --db service.db --actor tech-1 screening-algo evaluate DON-2 --id EV-2 --result hbsag:reactive:reactive,nonreactive:negative --result anti_hbc:nonreactive --result anti_hcv:nonreactive --result hiv_ag_ab:nonreactive --result syphilis:nonreactive --result nat_hbv:nonreactive --result nat_hcv:nonreactive --result nat_hiv:nonreactive # exit 1
```

Each `--result` is `MARKER:INITIAL[:REPEAT1,REPEAT2[:CONFIRMATORY]]`
with outcomes `nonreactive`, `reactive`, `invalid` and confirmatory
outcomes `positive`, `negative`, `indeterminate`, `invalid`. Exit 0
means release; exit 1 carries the full payload for hold or discard,
including per-marker state, reasons, next steps, and the confirmatory
pathway for repeat-reactive markers.

## Window-period residual risk

With `--incidence agent=rate` for all of `hbv`, `hcv`, `hiv`, and
`syphilis` (per 100,000 donor-years), the payload adds exact
residual risk per agent and for the panel: incidence times window
over 365 days, as a fraction. Per agent the shortest window in the
panel applies (HBV NAT at 20 days, not HBsAg at 38), so overlapping
markers never double-count one infection. The example above reports
a panel risk of `197/9125000` per donation.

## NAT minipools

A non-reactive pool clears every member. An invalid pool holds every
member for a repeat pool. A reactive pool is deconvoluted: split
into subpools of at most six, then individual discriminatory NAT for
members of a reactive subpool. Recording the pool with the
individual outcomes received so far holds the members still
outstanding and discards any individually reactive donation.

```bash
uv run veinline --db service.db --actor tech-1 screening-algo pool --id POOL-1 --marker nat_hiv --members DON-1,DON-2,DON-3 --result reactive --individual DON-2:reactive,DON-3:nonreactive # exit 1
```

## Summary and yield

`summary` reports, per marker and overall, exact fractions over the
recorded evaluations: initial-reactive rate, repeat-reactive rate,
confirmed yield (confirmed positives per marker result tested),
positive predictive value, and false-positive share over resolved
confirmatory outcomes. Empty denominators are `null`, never zero. It
also counts evaluations by decision and pool members by disposition,
exiting 1 while any evaluation is held/discarded or any pool member
is held or discarded.

```bash
uv run veinline --db service.db screening-algo summary # exit 1
```
