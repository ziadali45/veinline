# Haemoglobin variants and thalassaemia screening

Donors carry haemoglobin variants — sickle trait, HbC/E/D trait,
thalassaemia trait — that matter twice: for the donor's own health
and for which recipients their red cells may serve. Veinline
records confirmed variant patterns with their exact red-cell
indices, runs the screening algorithm that leads to confirmation,
and labels units sickle-negative only where that label is earned.
Every index and fraction is an exact fraction, never a float: a
Mentzer index on the 13 line or an HbA2 on 3.5% must classify the
same way on every machine. A variant present, an ineligible donor,
or screening that still needs action exits `1` with the payload
still printed; unusable input exits `2`.

## Screening: indices, then HPLC, then confirmation

Microcytic-hypochromic indices (MCV below 80 fL, MCH below 27 pg)
split on the Mentzer index, MCV divided by the RBC count. Below 13
favours thalassaemia trait and goes straight to HPLC; above 13
favours iron deficiency, so ferritin is checked first and iron
repletion precedes any HPLC; exactly 13 decides nothing and orders
both. An HPLC pattern only ever suggests a variant — trait keeps a
majority HbA beside a 25–45% variant peak, disease loses HbA, and
beta-thalassaemia trait shows HbA2 above 3.5% — and a suggestion
needs a second sample or a globin genotype before it is recorded
as the donor's pattern. A normal HPLC beside thalassaemia-side
indices points at alpha-thalassaemia trait, which HPLC cannot see,
so that combination goes to alpha-globin genotyping instead of
closing.

Ada's indices are microcytic with a Mentzer index of exactly
72/6 = 12, so screening orders HPLC, and the HPLC pattern (39%
HbS beside 58% HbA) suggests sickle trait pending confirmation:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 haemoglobin screen --id SCR-1 --donor D-1 --screened-on 2026-12-24 --mcv 72 --mch 22 --mchc 33 --rbc 6 --haemoglobin 13.2 --haematocrit 43.2 # exit 1
uv run veinline --db service.db --actor nurse-1 haemoglobin screen --id SCR-2 --donor D-1 --screened-on 2026-12-24 --mcv 72 --mch 22 --mchc 33 --rbc 6 --haemoglobin 13.2 --haematocrit 43.2 --hba 58 --hba2 2.5 --hbf 0.5 --hbs 39 # exit 1
```

Each screening decision is recorded and audited under the actor,
with its exact Mentzer index, reasons, and next tests. Screening a
donor whose pattern is already confirmed answers from the record
instead of manufacturing repeat HPLC work; `--fresh` screens from
indices alone.

## Recording a confirmed pattern

Confirmation records the variant, the method, the indices, and the
HPLC summary fractions (HbA2, HbF, and the variant peak) so the
pattern can be audited against its evidence. Captures that
contradict themselves are refused: a normal pattern carrying a
39% variant peak, beta-thalassaemia trait without raised HbA2, or
a trait peak outside 10–55% exits `2` and records nothing.
Indices may be given whole (`--mcv/--mch/--mchc/--haematocrit`) or
derived exactly from `--haematocrit` with `--rbc` and
`--haemoglobin`.

```bash
uv run veinline --db service.db --actor nurse-1 haemoglobin record --id HB-1 --donor D-1 --variant as --tested-on 2026-12-24 --method second_sample_hplc --mcv 72 --mch 22 --mchc 33 --rbc 6 --haemoglobin 13.2 --haematocrit 43.2 --hba2 2.5 --hbf 0.5 --variant-pct 39 # exit 1
uv run veinline --db service.db haemoglobin summary D-1 # exit 1
```

## Eligibility and sickle-negative labelling

Trait is not a deferral. HbAS, HbAC, HbAE, HbAD, and
thalassaemia-trait carriers donate at the ordinary haemoglobin
floor (12.5 g/dL female, 13.5 male) and their units serve general
recipients, labelled with the variant. Homozygous and compound
states — HbSS, HbSC, thalassaemia major or intermedia, HbH
disease — do not donate at any haemoglobin, and a unit from such a
donor is refused for every purpose.

Only a confirmed HbAA pattern earns the sickle-negative label for
neonatal, exchange, and intrauterine use. A non-sickle trait unit
(HbAC, beta-thalassaemia trait) is sickle-negative in fact but is
not labelled so for those recipients, whose units must be
variant-free rather than merely S-free; an untested donor is never
negative by default. Ada above is eligible and her units serve
general recipients, but none carries the neonatal label. Ben's
confirmed normal pattern does:

```bash
uv run veinline --db service.db --actor nurse-1 donor add --id D-2 --name "Ben Example" --blood-group A+ --date-of-birth 1988-06-15 --sex male --weight-kg 82
uv run veinline --db service.db --actor nurse-1 haemoglobin record --id HB-2 --donor D-2 --variant aa --tested-on 2026-12-24 --rbc 5 --haemoglobin 14 --haematocrit 42 --hba2 2.5 --hbf 0.5 --variant-pct 0
uv run veinline --db service.db haemoglobin summary D-2
```

## Panel prevalence and sickle-negative stock

`haemoglobin summary` without a donor reports exact prevalence:
each variant's latest-pattern donor count over donors screened
(screened or recorded), as an exact rate, percent, per-1000, and
1-in-N, plus the trait carrier rate. The same report lists
available red-cell units from confirmed HbAA donors in expiry
order — the sickle-negative stock neonatal and exchange work can
draw on. Only each donor's latest pattern counts, so a correction
from AA to AS removes that donor's units from the listing at once.

```bash
uv run veinline --db service.db haemoglobin summary # exit 1
```

One of the two screened donors carries a trait, so the carrier
rate is exactly 1/2 and the panel exits `1`; a panel with no
variant recorded exits `0`.
