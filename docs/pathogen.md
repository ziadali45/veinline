# Pathogen reduction treatment (PRT)

Pathogen reduction treats a component with a photosensitiser plus
light before issue, inactivating nucleic-acid-bearing pathogens.
Three methods are modelled as service protocols; each applies only
to the components its illumination geometry is validated for, and
red cells and cryoprecipitate have no protocol and are refused:

| Method | Components | Agent | Light | Volume band |
| ------ | ---------- | ----- | ----- | ----------- |
| `amotosalen_uva` | platelets, plasma | amotosalen 150 umol/L | UVA 3 J/cm2 | 255-325 ml platelets, 385-650 ml plasma |
| `riboflavin_uv` | platelets, plasma, whole blood | riboflavin 50 umol/L | UV 6.24 J/mL | 170-360 ml, 350-500 ml whole blood |
| `methylene_blue` | plasma | methylene blue 1 umol/L | visible light 180 J/cm2 | 235-315 ml |

The agent dose in a unit is concentration x volume, computed
exactly: 300 ml of platelets under amotosalen carries exactly
45 umol, and 280 ml of plasma under methylene blue exactly
7/25 umol. Illumination time must fall inside the protocol band
(amotosalen 3-6 minutes for platelets, 6-10 for plasma; riboflavin
5-15, whole blood 10-20; methylene blue 15-30). The treated volume
must be the unit's own volume and inside the band. A unit may be
treated once, while quarantined or available, before its expiry,
and not while frozen.

Treatment never extends expiry. Platelets are capped five days
after amotosalen treatment (seven after riboflavin), methylene-blue
plasma and riboflavin whole blood must move on within 24 hours,
and amotosalen or riboflavin plasma keeps its collection expiry
because it is frozen after treatment. The cap is written to the
unit in the same transaction as the treatment and its audit rows.

Efficacy is a log10-reduction table by pathogen class
(`enveloped_virus`, `non_enveloped_virus`,
`gram_positive_bacteria`, `gram_negative_bacteria`, `parasite`,
`bacterial_spore`), stated in whole logs rounded down so the
survival fraction is exact: amotosalen claims 6 logs against
enveloped viruses (survival 1/1000000) and 7 against vegetative
bacteria, but only 2 against non-enveloped viruses and nothing
against spores; methylene blue is weakest against gram-negative
organisms at 2 logs. The treatment payload carries the full table
for its method. Residual risk is an estimate from that table,
never a sterility claim.

After treatment, `check` records a quality check: pre- and
post-treatment platelet yield (in 10^9 platelets) for platelets,
haemolysis percent for plasma and whole blood, either where both
apply. Yield loss is exact -- 320 to 288 is exactly 10% -- and a
check passes when loss is at most 15%, the post-treatment yield is
at least 240, and haemolysis is under 0.8%. The latest check
decides: a unit is release-eligible when it is treated, its latest
check passes, and it is still quarantined or available inside its
capped expiry. `check` on an untreated unit, a failed check, and
`summary --unit` for an ineligible unit all exit 1 with the full
payload naming the reasons; unusable input exits 2. `summary`
without `--unit` aggregates treatments by method and component,
check outcomes, exact mean yield loss, worst haemolysis, capped
expiries, and how many treated units are currently releasable.

The walkthrough treats a plasma unit with methylene blue, fails
its first haemolysis check, and passes the second:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:300 --yield plasma:250
uv run veinline --db service.db pathogen summary --unit DON-1-PLS1 --at 2026-12-20T12:00 # exit 1
uv run veinline --db service.db --actor tech-1 pathogen check DON-1-PLS1 --id QC-0 --haemolysis-percent 0.3 --at 2026-12-20T12:00 # exit 1
uv run veinline --db service.db --actor tech-1 pathogen treat DON-1-PLS1 --id PRT-1 --method methylene_blue --illumination-minutes 20 --at 2026-12-20T13:00
uv run veinline --db service.db --actor tech-1 pathogen check DON-1-PLS1 --id QC-1 --haemolysis-percent 0.9 --at 2026-12-20T14:00 # exit 1
uv run veinline --db service.db --actor tech-1 pathogen check DON-1-PLS1 --id QC-2 --haemolysis-percent 0.3 --at 2026-12-20T15:00
uv run veinline --db service.db pathogen summary --unit DON-1-PLS1 --at 2026-12-20T16:00
uv run veinline --db service.db pathogen summary --at 2026-12-20T16:00
```
