# Rare blood programme

Some patients have antibodies against antigens almost every donor
carries: Rh-null patients need Rh-null blood (planning frequency
exactly 1/6,000,000), Bombay (Oh) patients need H-negative blood
(1/10,000 in the South Asian populations where Bombay donors are
found, far rarer in Europe), and Jr(a-) patients need Jr(a-) blood
(1/100,000). Frequencies are exact fractions, never floats, and are
planning figures — population-dependent estimates recorded so
screening arithmetic (`expected matches = donors × frequency`) is
identical on every machine. The catalogue also covers D--, p
(PP1Pk-), At(a-), Lan-, Hy-, Jo(a-), Vel- (1/4,000), Jk(a-b-), and
Lu(a-b-), each with the tested-negative antigens that define it and
the antibody it answers.

## Registering a rare donor

A registration claims a phenotype, so it must list every defining
antigen as tested negative; a Jr(a-) entry typed only K-negative is
refused as unproven. Consent is split: `--consent-contact` allows
recall for a matching patient, and `--consent-international`
additionally allows the de-identified profile to be shared with
other countries' rare-donor panels. An active entry without contact
consent, or a withdrawn entry keeping consent flags, exits `2`.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 rare-blood register --donor D-1 --phenotype jr_a_negative --negative Jra --negative K --country EG --centre "Cairo centre" --consent-contact --consent-international --registered-on 2026-12-20
uv run veinline --db service.db rare-blood search --antigen Jra --blood-group A+ --on 2026-12-24
uv run veinline --db service.db rare-blood search --phenotype rh_null --on 2026-12-24 # exit 1
```

Search matches an antigen profile against registry donors and
frozen units together: only tested negatives match (untyped is not
negative), a patient `--blood-group` keeps red-cell-compatible
matches with the exact group first, donors rank by extra typed
negatives, and frozen units by earliest expiry. Paused, withdrawn,
or currently deferred donors drop out unless `--include-inactive`
is given. No match exits `1` with the empty payload still printed,
so a shortage is scriptable rather than silent.

## Freezing rare units

Rare units are glycerolised and frozen for up to ten years:
high-glycerol (40%) units store at −80 °C, low-glycerol (20%) units
at nitrogen temperatures, and the recorded concentration and
temperature must match the claimed method. The unit's phenotype,
blood group, and antigen profile must agree with the donor and
registry records — a frozen label never claims a negative the
registry never typed. Each freeze writes its glycerolisation event
(pre/post volumes, concentration, actor) in the same transaction.

```bash
uv run veinline --db service.db --actor tech-1 rare-blood freeze --id FRZ-1 --donor D-1 --phenotype jr_a_negative --source-unit SRC-1 --volume-ml 280 --negative Jra --negative K --location FREEZER-1 --event-id EV-1 --at 2026-12-20T10:00
uv run veinline --db service.db --actor tech-1 rare-blood freeze --id FRZ-2 --donor D-1 --phenotype jr_a_negative --source-unit SRC-2 --volume-ml 280 --negative Jra --negative K --location FREEZER-1 --event-id EV-3 --at 2026-12-20T11:00
```

## Thawing and wash quality checks

Deglycerolisation washes the glycerol out and is judged on exact
recovery: recovered red-cell volume over pre-freeze volume, so
182 of 210 mL is exactly 260/3 %, not a rounded 86.7. Release
needs recovery at least 80%, haemolysis strictly below 1%,
haematocrit 35–65%, and residual glycerol at most 1%; every failed
limit is named. An automated closed wash keeps sterility for
14 days refrigerated, a manual open wash for 24 hours. A failed
check discards the unit in the same transaction — washed cells
cannot be re-frozen — and exits `1` with the check payload.

```bash
uv run veinline --db service.db --actor tech-1 rare-blood thaw FRZ-1 --id CHK-1 --event-id EV-2 --pre-freeze-rbc-ml 210 --recovered-rbc-ml 182 --haematocrit-pct 45 --haemolysis-pct 0.5 --residual-glycerol-pct 0.25 --pre-volume-ml 300 --post-volume-ml 260 --at 2027-01-05T09:00
```

## International requests

A request from another country's centre records the phenotype,
required antigen profile, patient group and opaque reference,
units needed, urgency (routine 14 days, urgent 72 hours, emergency
24 hours), and deadline. Recording it assesses local cover in
order — frozen stock first, then active registry donor recall,
then international escalation — and exits `1` when local cover
falls short. The workflow then moves `submitted → searching →
matched → shipped → fulfilled`; matching reserves a unit against
other open requests, and shipping moves the unit itself to
`shipped` in the same transaction.

```bash
uv run veinline --db service.db --actor coord-1 rare-blood request --id REQ-1 --phenotype jr_a_negative --antigen Jra --antigen K --blood-group A+ --units 1 --country GB --centre "London centre" --patient-ref PAT-7 --urgency urgent --needed-by 2026-12-23T10:00 --at 2026-12-20T10:00
uv run veinline --db service.db --actor coord-1 rare-blood request-advance REQ-1 --to searching --at 2026-12-21T09:00
uv run veinline --db service.db --actor coord-1 rare-blood request-advance REQ-1 --to matched --matched-unit FRZ-2 --matched-donor D-1 --at 2026-12-21T10:00
uv run veinline --db service.db --actor coord-1 rare-blood request-advance REQ-1 --to shipped --at 2026-12-21T11:00
uv run veinline --db service.db --actor coord-1 rare-blood request-advance REQ-1 --to fulfilled --at 2026-12-22T09:00
```

## Registry summary

`rare-blood summary` reports registered/active/international-consent
donors, donors and frozen units per phenotype with exact
frequencies, frozen/thawed/shipped/discarded stock, expired frozen
units, open and overdue requests, and exact thaw pass rate and mean
recovery. It exits `1` when expired stock or an overdue open
request needs action.

```bash
uv run veinline --db service.db rare-blood summary --on 2026-12-24
```
