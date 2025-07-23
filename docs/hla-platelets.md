# HLA-matched platelet support

Platelets carry HLA class I (the A and B loci) but not class II, so a
patient who has made anti-HLA antibodies — after transfusion or
pregnancy — can destroy random-donor platelets within hours. The
count does not rise, and the patient is *refractory*. The `hla`
commands support that patient end to end: HLA-A/B typing for patient
and donors, anti-HLA antibody panels with an exact panel-reactive
antibody (PRA) percentage, corrected count increment (CCI) episodes
that judge whether each transfusion worked, and a ranked list of
typed donors to transfuse from next. Every mutation needs `--actor`
and writes an audit row in the same transaction.

## Typing

Typing covers the A and B loci, two alleles each, written as
comma-separated pairs (`02:01,03:01`); full spellings (`A*02:01`) are
accepted and stored canonically, sorted within each locus. The
allele panel is the same closed panel the cord registry types
against: an allele the service does not list is refused
(`unknown_hla_allele`, exit 2), never truncated to a broader
specificity. Recording a typing replaces the previous snapshot
whole. A donor must be registered before they can be typed; a
patient is an opaque hospital reference, never a name.

## Antibodies and PRA

An antibody panel names the antigens the patient's antibodies target
(`A11,B35` — antigen level, because that is what antibodies
recognise) and how many panel cells reacted. The PRA percentage is
derived from those counts exactly — 1 reactive cell of 3 is
`100/3`%, not 33.3 — and classifies sensitisation: 0% unsensitised,
above 0 sensitised, 80% or more highly sensitised, reacting against
most of the donor pool. Panels are append-only history and the
latest panel decides today's specificities. A specificity against
the patient's own antigen is refused from either direction
(`antibody_against_self`): that pairing is a recording error, and
letting it stand would exclude every correctly matched donor.

## CCI and refractoriness

Each transfusion is judged by its corrected count increment:

```
CCI = (post - pre count) x 1000 x BSA / dose
```

with counts in x10^9/L, body-surface area in m2, and dose in x10^11
platelets transfused — all exact fractions, so no rounding decides
the threshold. A one-hour CCI below 7,500 is a poor increment
(recovery: antibody-destroyed platelets never circulate); a 24-hour
CCI below 4,500 is poor survival, which bleeding, sepsis, and
splenomegaly also cause. Refractoriness is a pattern, not one bad
increment: two consecutive poor one-hour CCIs, with no adequate
one-hour recovery between them. Recording the episode that completes
that pattern exits `1` with the full assessment payload; a single
poor increment, or poor 24-hour survival alone, exits `0` as a poor
response to investigate.

## Matching donors

`match` grades every typed donor by mismatched antigens — distinct
donor antigens the patient lacks, so a homozygous mismatch counts
once — using the Duquesne grades:

| Grade | Meaning |
| ----- | ------- |
| `A` | No mismatched antigen |
| `BU` | One mismatch, cross-reactive with a patient antigen |
| `BX` | One mismatch, not cross-reactive |
| `C` | Two mismatches |
| `D` | Three or four mismatches |

Cross-reactivity uses the service's closed table of cross-reactive
groups (CREGs) — antigens sharing public epitopes, such as A1/A3/A11
or B35/B51. Grade is not the whole story: a donor carrying an
antigen the patient's latest panel targets is excluded however good
the grade (antigen-negative selection), and so is a donor named in
`--crossmatch-incompatible`. What remains is ranked grade first,
then crossmatch-compatible (`--crossmatch-compatible`) before
untested, then donor id. Excluded donors are reported with their
reason codes, not hidden. When no donor is selectable — including
when the patient is not typed yet — `match` prints that payload and
exits `1`: a negative answer, not an error. Unusable input exits
`2` as everywhere else.

## Walkthrough

A refractory patient, typed and sensitised against A11, with three
typed donors: one exact, one carrying the targeted A11, one BX.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db hla match P-1 # exit 1
uv run veinline --db service.db --actor tech-1 hla type --patient P-1 --a 02:01,03:01 --b 07:02,44:02 --at 2026-12-24T09:30
uv run veinline --db service.db --actor tech-1 hla antibody P-1 --id AB-1 --specificities A11 --reactive 40 --panel-total 100 --at 2026-12-24T10:00
uv run veinline --db service.db --actor nurse-1 hla cci P-1 --id CCI-1 --timing one_hour --pre 10 --post 15 --bsa 1.8 --dose 3 --at 2026-12-24T12:00
uv run veinline --db service.db --actor nurse-1 hla cci P-1 --id CCI-2 --timing one_hour --pre 12 --post 16 --bsa 1.8 --dose 3 --at 2026-12-25T12:00 # exit 1
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-06-15 --sex male --weight-kg 80
uv run veinline --db service.db --actor nurse-1 donor add --id D-3 --name "Cid Example" --blood-group B+ --date-of-birth 1995-01-20 --sex male --weight-kg 74
uv run veinline --db service.db --actor tech-1 hla type --donor D-1 --a 02:01,03:01 --b 07:02,44:02 --at 2026-12-25T13:00
uv run veinline --db service.db --actor tech-1 hla type --donor D-2 --a 02:01,11:01 --b 07:02,44:02 --at 2026-12-25T13:05
uv run veinline --db service.db --actor tech-1 hla type --donor D-3 --a 02:01,26:01 --b 07:02,44:02 --at 2026-12-25T13:10
uv run veinline --db service.db hla match P-1 --crossmatch-compatible D-3
```

The second CCI is 2,400 — the second consecutive poor one-hour
increment — so it exits `1` as refractory. The match then ranks D-1
(grade A) ahead of D-3 (grade BX, crossmatch-compatible) and reports
D-2 excluded: its A11 is exactly what the patient's antibody
targets, BU grade notwithstanding.
