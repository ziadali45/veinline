# Platelet bacterial screening

`bacterial-screening` cultures a sample from every platelet unit or
pool, because platelets stored at room temperature let a contaminant
introduced at collection multiply in the bag. Sampling and
inoculation happen no earlier than 24 hours after collection —
earlier sampling misses organisms still in lag phase — into aerobic
and, for large-volume delayed sampling, anaerobic bottles of 4–10 ml
each, incubated at 35–37 °C. Sibling components from the same
donation are registered against the sample so a positive signal can
move them all at once.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor tech-1 bacterial-screening sample BS-1 --unit PLT-1 --donation DON-1 --kind pool --collected-at 2027-01-10T09:00 --sampled-at 2027-01-11T15:00 --inoculated-at 2027-01-11T16:00 --aerobic-ml 9 --anaerobic-ml 9 --at 2027-01-11T16:00
uv run veinline --db service.db --actor tech-1 bacterial-screening sibling BS-1 RBC-1 --donation DON-1 --state issued --hospital H-1 --at 2027-01-11T17:00
uv run veinline --db service.db --actor tech-1 bacterial-screening event BS-1 EV-1 --kind negative_to_date --occurred-at 2027-01-12T16:00 --at 2027-01-12T16:00
uv run veinline --db service.db bacterial-screening assess BS-1 --at 2027-01-12T17:00
uv run veinline --db service.db --actor tech-1 bacterial-screening event BS-1 EV-2 --kind positive_signal --bottle aerobic --occurred-at 2027-01-13T10:00 --at 2027-01-13T10:00 # exit 1
uv run veinline --db service.db bacterial-screening assess BS-1 --at 2027-01-13T11:00 # exit 1
```

## Negative-to-date release and the seven-day shelf

After 24 hours of incubation with no signal the culture is
negative-to-date and the unit is releasable while the bottles keep
incubating; `assess` exits `1` until then, and a final negative
closes the culture at 120 hours. The shelf-life extension from five
days to seven is earned, not assumed: both bottles inoculated, at
least 8 ml in each and 16 ml in total, inoculation 24–48 hours post
collection, a negative-to-date result, and no positive signal at any
point. `assess` names every failed condition, so a single-bottle or
late-sampled unit stays on the five-day shelf with the reason
attached.

## A positive signal quarantines first, classifies second

A positive signal — even after negative-to-date release, as above —
quarantines the unit and moves every sibling in the same
transaction: in-stock siblings quarantine, issued siblings get a
recall notice, transfused siblings a lookback referral. Gram stain,
organism identification and a confirmatory repeat then classify it.
The same organism in the patient (`patient --organism ...`), a
confirmatory repeat that grows it again, or both bottles flagging
prove a true positive: the unit and in-stock siblings are discarded.
Skin flora such as *Staphylococcus epidermidis* in a single bottle
whose confirmatory repeat stays negative is a false positive — a
sampling contaminant — and releases the quarantine, though the
seven-day extension is forfeited. A non-skin organism in one bottle
with a quiet repeat stays indeterminate rather than being waved
away. `summary` reports initial-positive, true-positive and
false-positive contamination rates per 10,000 screened units as
exact fractions, and exits `1` while any positive awaits
classification.
