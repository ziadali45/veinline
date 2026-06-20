# Autologous predeposit

`autologous` banks a patient's own blood ahead of elective surgery.
A programme names the patient reference, the operating day, and how
many units to bank (one to four). Donations are spaced at least seven
days apart, the last one lands at least 72 hours before surgery so
circulating volume recovers, and every unit must still be in date on
the operating day — red cells keep 42 days, so the schedule is
planned latest-first to keep units freshest. `enrol` answers with
that schedule and exits `1` when the calendar cannot bank the
requested units in date (`insufficient_time_before_surgery`).

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 autologous enrol AP-1 --ref PAT-9 --surgery-on 2027-01-15 --units 3 --at 2026-12-01T09:00
uv run veinline --db service.db --actor nurse-1 autologous bank AU-1 --programme AP-1 --donated-on 2026-12-29 --haemoglobin 128 --at 2026-12-29T09:00
uv run veinline --db service.db --actor nurse-1 autologous bank AU-2 --programme AP-1 --donated-on 2027-01-05 --haemoglobin 126 --at 2027-01-05T09:00
uv run veinline --db service.db --actor nurse-1 autologous bank AU-3 --programme AP-1 --donated-on 2027-01-12 --haemoglobin 124 --at 2027-01-12T09:00
uv run veinline --db service.db autologous standing AP-1
```

Each donation is gated on haemoglobin: below 110 g/L the bank exits
`2` (`autologous_haemoglobin_below_floor`), because predeposit must
not anaemise the patient it protects. Donations closer than seven
days, inside the 72-hour window, or beyond the requested count are
refused the same way, with the reason named.

## No crossover, ever

A banked unit has exactly three exits — `transfuse`, `discard`, and
`expire` — all terminal, all audited. There is deliberately no
command that releases an autologous unit to general inventory: the
donor was never screened to allogeneic standards and the labelling
promise was "for this patient only". An unused unit is discarded,
not crossed over.

```bash
uv run veinline --db service.db --actor nurse-1 autologous transfuse AU-1 --on 2027-01-15 --at 2027-01-15T11:00
uv run veinline --db service.db --actor nurse-1 autologous discard AU-2 --on 2027-01-16 --at 2027-01-16T09:00
```

## Postponed surgery

Postponement is where predeposit quietly fails: units banked for the
original date expire before the new one. `standing --surgery-on`
judges the banked reserve against any operating day and exits `1`
while a shortfall stands, naming `units_expire_before_surgery` and
`reserve_shortfall` while re-donation is still possible:

```bash
uv run veinline --db service.db autologous standing AP-1 --surgery-on 2027-02-20 # exit 1
```
