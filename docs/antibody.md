# Red-cell antibody investigation

`antibody` works a positive screen through an identification panel to
a signed-off specificity, and keeps the permanent historical record
that follows the patient afterwards. A case is opened against one
sample; panel cells are recorded with their antigen profile including
zygosity — `--homozygous` for antigens carried in double dose,
`--heterozygous` for single dose — and reaction grades `0` to `4` for
the antiglobulin phase plus an optional enzyme phase.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 antibody open AB-1 --ref PAT-9 --sample SMP-1 --screen positive --at 2027-01-10T09:00
uv run veinline --db service.db --actor nurse-1 antibody cell AB-1 1 --homozygous K --heterozygous C,e --grade 3 --at 2027-01-10T10:00
uv run veinline --db service.db antibody analyse AB-1 # exit 1 until resolved
uv run veinline --db service.db --actor nurse-1 antibody conclude AB-1 --specificities K --at 2027-01-10T12:00
uv run veinline --db service.db antibody history --ref PAT-9 # exit 1: anti-K stands
```

## Ruling out needs the right dose

Exclusion is where zygosity bites. Kidd, Duffy and MNS antibodies
show dosage — they may not react with single-dose cells — so
`anti-Jka`, `anti-Fya`, `anti-S` and their kin are ruled out only by a
non-reactive cell carrying the antigen in double dose. A heterozygous
non-reactive cell never excludes them; that is exactly how anti-Jka
gets missed. For the other systems (Rh, Kell, Lewis and the rest) any
antigen-positive non-reactive cell excludes. `analyse` reports the
exact ruled-out set, the candidates still standing, and the cells
that did the excluding, per specificity.

## Identification is 3+3

A specificity is positively identified only when every
antigen-positive cell reacts, every antigen-negative cell does not,
and at least three of each are on the panel — the 3+3 rule, a Fisher
exact p of at most 1/20. The exact p-value is reported as a fraction
for every candidate. A perfect pattern short of 3+3 is `probable`,
not identified, and reactive cells no candidate explains are named
as unexplained: a second antibody, or one off the panel. Enzyme-phase
clues are flagged too — reactivity only in the enzyme phase, and
antiglobulin reactivity that vanishes in enzyme where a Duffy or MNS
candidate stands (enzymes destroy those antigens).

## History never evanesces

Concluding a clinically significant specificity writes it to the
patient's permanent historical record in the same transaction, and
`history-record` files one identified elsewhere. Antibodies evanesce:
a later screen may be negative while the risk on re-exposure remains,
so `antibody history --ref PAT-9` answers from the permanent record
alone and exits `1` while antigen-negative units stay required,
however quiet the latest sample looks. A specificity the panel rules
out cannot be concluded — that contradiction is resolved at the
bench, not signed over. Cold specificities such as anti-Lea or
anti-P1 conclude without an antigen-negative requirement.
