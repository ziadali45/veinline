# Molecular blood group genotyping

Serology types what a donor's red cells express; genotyping reads the
alleles behind that expression. The two mostly agree, and where they
disagree the disagreement is often the clinically interesting part: a
weak D, partial D, or DEL donor can type D-negative while carrying an
`RHD` allele, and a GATA-silenced `FY*02N.01` allele is present in the
genome while its Fyb antigen never reaches the red-cell surface, giving
the Fy(a-b-) picture. `genotype` records one molecular panel per donor,
derives the predicted phenotype from the allele pairs, and reports
every place the prediction and the recorded serology disagree.

## The panel and the derivation table

A panel is a set of diploid allele calls, one per gene, written
`GENE=allele/allele`. Alleles may be full (`FY=FY*01/FY*02N.01`) or the
suffix after the gene's star (`FY=01/02N.01`, `RHCE=Ce/ce`). The panel
is closed: an allele it does not list is refused (`unknown_allele`,
exit 2), never guessed at. A panel may cover a subset of the genes; it
then predicts only what it tested.

One allele contributes the antigens listed; a predicted antigen is
positive when either allele contributes it, and negative when its gene
was tested and neither allele does:

| Gene   | Alleles                              | Antigens contributed        |
| ------ | ------------------------------------ | --------------------------- |
| `ABO`  | `*A1`, `*A2` / `*B` / `*O`           | A / B / none                |
| `RHD`  | `*01`, `*01W.1`–`.3`, `*05.01`, `*06.01`, `*01EL.1` / `*01N.01` | D (normal, weak, partial, or DEL) / none |
| `RHCE` | `*Ce` / `*cE` / `*ce` / `*CE`        | C+e / c+E / c+e / C+E       |
| `KEL`  | `*01` / `*02`                        | K / k                       |
| `FY`   | `*01` / `*02` / `*02W.01` / `*02N.01` | Fya / Fyb / weak Fyb / none (GATA-silenced) |
| `JK`   | `*01` / `*02` / `*02N.01`            | Jka / Jkb / none            |
| `GYPA` | `*01` / `*02`                        | M / N                       |
| `GYPB` | `*03` / `*04` / `*03N.01`            | S / s / none                |

Lewis (Lea/Leb) has no gene on the panel, so a genotype never predicts
it: untested stays untyped, exactly as in phenotyping. Variant alleles
raise flags on the prediction: `weak_d` (types 1–3), `partial_d` (DV,
DVI), `del_d`, `fy_gata_silencing`, `weak_fyb`, and `abo_a2_subgroup`.

Recording replaces the donor's panel whole. Adding a newly tested gene
is ordinary recording; changing or dropping an established call is a
correction and needs `--correction-reason`, audited with the change.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-07-11 --sex male --weight-kg 82
uv run veinline --db service.db --actor tech-1 phenotype record D-1 --negative Fya --negative Fyb --negative K --positive k --tested-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 genotype record D-1 --call ABO=O/O --call RHD=01EL.1/01N.01 --call RHCE=ce/ce --call KEL=02/02 --call FY=02N.01/02N.01 --call JK=01/02 --call GYPA=01/02 --call GYPB=04/04 --tested-at 2026-12-21T08:00
uv run veinline --db service.db genotype show D-1
uv run veinline --db service.db genotype predict D-1
```

`genotype predict` reports the predicted ABO/Rh group (here O+: the DEL
allele expresses D below serology's threshold), the A subgroup and D
expression (`normal`, `weak`, `partial`, `del`, `negative`), predicted
positive and negative extended antigens, the variant flags with their
alleles, and whether the predicted antigen-negative set puts the donor
on the rare-donor registry under the same rules as
[phenotyping](rare-donors.md) — here Fy(a-b-) from the homozygous
GATA-silenced `FY` alleles. That predicted negative set is what feeds
rare-donor matching from genotype: an untested gene never counts as
negative.

## Serology-vs-genotype discrepancies

`genotype discrepancies` compares every genotyped donor's prediction
against their recorded blood group and phenotype snapshot (or one
donor's, when named). Concordant and untyped antigens produce nothing.
Each disagreement is classified:

- **Explained** — a variant allele accounts for it: weak, partial, or
  DEL D typing D-negative (`explained_d_variant`), weak Fyb typing
  Fyb-negative, or a Bombay (Oh) marker masking A/B alleles behind an
  O-like type (`bombay_masked_abo`). A GATA-silenced Fyb typing
  Fyb-negative is not a discrepancy at all: it is concordant.
- **Unexplained** — `abo_mismatch`, `d_mismatch`, or
  `antigen_mismatch` with no variant to account for it. Treat these as
  sample-identity or recording problems until proven otherwise.

Finding any discrepancy, explained or not, exits `1` with the full
payload, so the follow-up can be scripted. D-1 above has exactly one:
the explained DEL.

```bash
uv run veinline --db service.db genotype discrepancies # exit 1
uv run veinline --db service.db genotype discrepancies D-1 # exit 1
```

## Donors by variant

`genotype variant-donors` lists donors whose panel carries one variant
flag — the weak D donors whose units need D-positive handling, the
DEL donors serology calls negative, the GATA-silenced Fy(a-b-) donors.
`--antigen` additionally requires a predicted antigen-negative, so the
list can double as a recruitment shortlist; `--active-only` keeps only
donors recruitable on the `--on` date. An empty list exits `0`.

```bash
uv run veinline --db service.db --actor tech-1 genotype record D-2 --call ABO=A1/O --call RHD=01W.1/01N.01 --call KEL=01/02 --tested-at 2026-12-21T09:15
uv run veinline --db service.db genotype variant-donors --variant weak_d --on 2026-12-24
uv run veinline --db service.db genotype variant-donors --variant fy_gata_silencing --antigen K --active-only --on 2026-12-24
uv run veinline --db service.db genotype discrepancies D-2
```

## Correcting a call

When a repeat panel overturns an established call, record the corrected
panel with the reason. Without `--correction-reason` the command is
refused (`correction_reason_required`, exit `1`) and nothing changes.

```bash
uv run veinline --db service.db --actor tech-1 genotype record D-2 --call ABO=A1/O --call RHD=01W.1/01N.01 --call KEL=02/02 --tested-at 2026-12-22T08:00 # exit 1
uv run veinline --db service.db --actor tech-1 genotype record D-2 --call ABO=A1/O --call RHD=01W.1/01N.01 --call KEL=02/02 --tested-at 2026-12-22T08:00 --correction-reason "repeat panel overturned the KEL call"
uv run veinline --db service.db genotype predict D-2
```

Add `--json` before `genotype` on any of these commands for the
machine-readable payload, including calls, prediction, variant flags,
rare classification, and discrepancy detail.
