# Donor phenotyping and the rare-donor registry

Extended antigen typing (phenotyping) records which antigens a
donor's red cells lack and which they carry, beyond the ABO/Rh group.
That is what lets the service recruit antigen-negative donors for
patients with antibodies, and keep a registry of donors whose
combination is rare. Antigen names come from the same closed list an
order line may require a unit to lack — `C c E e K k Fya Fyb Jka Jkb
S s M N Lea Leb`, case-sensitive because `C` and `c` are different
antigens. An antigen that was not tested is untyped, which is never
treated as negative.

Recording a phenotype stores one complete panel snapshot (tested
negatives, tested positives, method `serology` or `genotype`, and the
testing time), replacing the previous snapshot whole. Extending a
panel with newly typed antigens is ordinary recording; flipping or
dropping an established result is a correction and needs
`--correction-reason`, which is written to the audit trail with the
change. The Bombay (Oh) phenotype is an explicit `--bombay` marker,
never inferred from ordinary typing.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-07-11 --sex male --weight-kg 82
uv run veinline --db service.db --actor tech-1 phenotype record D-1 --negative Fya --negative Fyb --positive K --tested-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 phenotype record D-2 --negative K --negative c --positive E --method genotype --tested-at 2026-12-20T10:15
uv run veinline --db service.db phenotype show D-1
```

`phenotype show` reports the panel, its completeness against the
16-antigen list (typed count and which antigens are still missing),
and whether the donor is rare, with the reasons. A donor is on the
rare-donor registry when any of these documented rules match their
tested-negative antigens:

| Reason code                | Rule                                             |
| -------------------------- | ------------------------------------------------ |
| `bombay`                   | Bombay (Oh) marker recorded                      |
| `fy_a_b_negative`          | Fy(a-b-): Fya and Fyb negative                   |
| `jk_a_b_negative`          | Jk(a-b-): Jka and Jkb negative                   |
| `s_s_negative`             | S-s-: S and s negative                           |
| `k_negative_rh_pattern`    | K-negative with c- or E-                         |
| `multiple_antigen_negative` | five or more panel antigens negative            |

## Registry, recruitment match, and coverage

The registry lists rare donors, including deferred ones (their typing
matters when they return); `--active-only` keeps only donors
recruitable on the `--on` date. `--antigen` narrows to rare donors
typed negative for every antigen named, and `--blood-group` to one
group. An empty registry answer still exits `0`.

```bash
uv run veinline --db service.db phenotype rare-donors --on 2026-12-24
uv run veinline --db service.db phenotype rare-donors --antigen K --active-only --on 2026-12-24
```

`phenotype match` answers the recruitment question for one patient:
active donors (never deferred ones, and not only rare ones) typed
negative for every `--antigen` named. With `--blood-group` (the
patient's group) only red-cell-compatible donors qualify, exact group
first. No matching donor is a negative answer: exit `1` with the same
payload, so the shortage can be scripted.

```bash
uv run veinline --db service.db phenotype match --antigen K --blood-group A+ --on 2026-12-24
uv run veinline --db service.db phenotype match --antigen Jka --antigen Jkb --on 2026-12-24 # exit 1
```

`phenotype coverage` shows how far typing has reached into the active
donor base: typed and rare counts overall, then per antigen how many
active donors are typed and how many of those are negative — the
numbers that say where the next phenotyping drive should aim.

```bash
uv run veinline --db service.db phenotype coverage --on 2026-12-24
```

## Correcting a result

When repeat testing overturns an established result, record the
corrected panel with the reason. Without `--correction-reason` the
command is refused (`correction_reason_required`, exit `1`) and
nothing changes.

```bash
uv run veinline --db service.db --actor tech-1 phenotype record D-1 --negative Fya --negative Fyb --negative K --tested-at 2026-12-21T08:00 --correction-reason "repeat serology overturned the K result"
uv run veinline --db service.db phenotype show D-1
```

Add `--json` before `phenotype` on any of these commands for the
machine-readable payload, including completeness and rare reasons.
