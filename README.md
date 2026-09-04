# Veinline

Veinline is a command-line operations system for a blood transfusion
service. It follows a unit of blood from donor registration through
donation, component preparation, laboratory testing, storage,
hospital ordering, allocation, crossmatching, issue, cold-chain
transport, returns, transfusion, and vein-to-vein traceability — with an audit record for every mutation.

## Install

Veinline needs Python 3.10 or newer. Runtime dependencies are
`structlog` (structured mutation logs), `prometheus-client`
(metrics exposition), and `sentry-sdk` (opt-in error tracking);
storage is SQLite from the standard library.

```bash
uv sync --locked
```

That creates `.venv` with the `veinline` console script. Every
example below runs it through `uv run`.

## Quick start

Create the database, register a donor, assess eligibility, collect a
donation, derive components, and record a first test result:

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation assess D-1 --id A-1 --on 2026-12-20 --haemoglobin 140
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db component list
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-20T12:00
uv run veinline --db service.db test panel DON-1 # exit 1
uv run veinline compat check --donor O- --recipient AB+ --component red_cells
```

`test panel` exits `1` here because the panel is incomplete: that is
a negative answer, not an error. Add `--json` to any command for
machine-readable output.

## Command overview

Global flags come before the command: `--db` (default
`veinline.db`), `--json`, `--actor` (required for every mutation and
written to the audit trail), and `--version`.

| Command     | Covers                                                        |
| ----------- | ------------------------------------------------------------- |
| `init`      | Create or migrate the database                                |
| `donor`     | Registration, listing, eligibility assessment                 |
| `compat`    | Blood compatibility questions (no database needed)            |
| `session`   | Collection session planning and lifecycle                     |
| `donation`  | Collection, quarantine/release/discard, assessment, deferral  |
| `component` | Derivation, pooling, splitting, processing, traceability      |
| `reaction`  | Adverse donor reactions and follow-ups                        |
| `inventory` | Storage locations, stock, targets, temperature excursions     |
| `test`      | Laboratory results, release panel, lookback, antibodies       |
| `hospital`  | Hospital customers and their ordering status                  |
| `order`     | Hospital orders, allocation, crossmatch, antigen typing       |
| `dispatch`  | Issue notes, transport shipments, custody, unit returns       |
| `recipient` | Opaque recipient references and antibody history              |
| `transfusion` | Transfusion records for issued units                       |
| `trace`     | Vein-to-vein trace by unit or donor (lookback)                |
| `phenotype` | Donor phenotyping, rare-donor registry, recruitment match     |
| `genotype`  | Molecular genotyping, predicted phenotype, discrepancies      |
| `vigilance` | Adverse transfusion reactions, investigation, sibling recall  |
| `apheresis` | Machine registry, appointment booking, schedule, utilisation |
| `quality`   | Nonconformances, CAPA actions, controlled documents, overdue  |
| `report`    | Collections, issues, wastage, cover, retention, forecasting   |
| `operator`  | Operator registry and roles (viewer/operator/admin)           |
| `backup`    | Consistent backup with manifest, verification, restore        |
| `data`      | Export/import donor, hospital, and location registries        |
| `billing`   | Price lists, hospital contracts, invoices, statements, overdue |
| `recruitment` | Donor campaigns, invitations, contact preferences, progress |
| `logistics` | Mobile session vehicles, crew, equipment checklist, route plans |
| `routes` | Distribution route optimisation: exact grid sequencing, cold-chain legs |
| `consumables` | Reagent lots, FEFO issue to sessions, waste, par-level low stock |
| `equipment` | Asset register, calibration/maintenance checks, overdue chase |
| `maintenance` | Class-interval schedules, breakdown MTBF/MTTR, parts, contracts |
| `qc` | Laboratory QC lots, Westgard runs, status, Levey-Jennings chart |
| `screening` | Donor questionnaire, deferral rule catalogue, derived deferrals |
| `transfer`  | Inter-site stock transfers, site targets, receipt reconciliation |
| `competency` | Staff training, competency assessment, matrix, renewal chase |
| `neonatal`  | Neonatal patients, weight-based volumes, aliquot sets, exposure |
| `audit`     | Clinical audit topics, cycles, exact compliance, re-audit    |
| `stemcell`  | Cord blood units, HLA match search, cell dose, reservation    |
| `therapeutic` | Therapeutic apheresis patients, courses, sessions, volumes |
| `ferritin`  | Donor ferritin, iron status, interval, trend, at-risk list  |
| `iron-program` | Donor iron courses, exact packs, adherence, response, cost |
| `pbm`       | Pre-op anaemia screening, iron/TXA plan, salvage, bundle    |
| `mtp`       | Massive transfusion protocol: criteria, packs, ratios       |
| `eqa` | External quality assessment schemes, distributions, z-scores |
| `custody`   | Lab sample chain of custody, acceptance, aliquots, disposal |
| `health`    | Read-only health check (integrity/schema/recency), metrics, Prometheus exposition |
| `counselling` | Donor notification, attempts, counselling, partner tasks, overdue |
| `pathogen`  | Pathogen reduction treatment, quality checks, release state |
| `accreditation` | Standards catalogue, clause evidence, assessment, readiness |
| `hla`       | HLA-A/B typing, antibody PRA, CCI refractoriness, donor match |
| `wastage`   | Root-caused wastage events, target bands, Pareto, expiry risk |
| `reactions` | Transfusion reaction workups: grading, imputability, rates |
| `screening-algo` | Infectious panel, repeat-reactive rule, NAT pools, yield |
| `haemoglobin` | Hb variants, Mentzer screening, sickle-negative labelling |
| `inventory-opt` | Par levels, reorder point, policy simulation, shelf age |
| `forecast-adv` | Holt-Winters forecasting, backtest selection, prediction |
| `retention` | Donor lifecycle, cohort curves, lapse risk, reactivation |
| `exchange`  | Red-cell exchange plans, HbS targets, iron balance, sessions |
| `rare-blood` | Rare phenotypes, registry search, frozen units, requests |
| `rostering` | Workforce shifts, skill requirements, availability, working time |
| `donor-safety` | Donor adverse events, follow-up chase, exact rates |
| `appointments` | Session plans, chair/staff capacity, booking, waitlist |
| `audit-dataset` | National audit returns, completeness, benchmark, funnel outliers |
| `cold-chain` | IQ/OQ/PQ qualification, temperature mapping, excursion impact |
| `sla` | Hospital service levels: windows, fill/on-time rates, credits, at-risk |
| `component-qc` | Component QC sampling, specification limits, monthly standing |
| `eligibility` | Advanced donor eligibility: medication database, travel, IRA score |
| `committee` | Hospital transfusion committee: cadence, KPI pack, actions |
| `donor-panel` | Typed donor panel: antigen coverage targets, retention, readiness |
| `fractionation` | Recovered/source plasma pools, inventory hold, shipment, yield, lookback |
| `capacity` | Donor centre capacity plans, scenarios, demand-gap summary |
| `shortage` | Blood shortage playbook: days of cover, alert levels, actions |
| `recall-campaign` | Targeted donor recall: segment, channel mix, funnel, stop rules |
| `thresholds` | Transfusion thresholds: Hb/platelet/INR/fibrinogen, overrides |
| `site-eval` | Donor session site evaluation: exact scoring, yield, cost, keep/relocate/drop |
| `consent` | Donor consent: scoped versioned grants, withdrawal effects, exact coverage |
| `remote-issue` | Remote blood fridge: par stock, electronic issue, excursion, replenishment |
| `autologous` | Autologous predeposit: schedule, haemoglobin gate, no-crossover units |
| `directed` | Directed donations: deferral honoured, irradiation, confidential exclusion |
| `administration` | Bedside administration: two-person check, two clocks, vitals, volume |
| `antibody` | Antibody investigation: dosage rule-out, 3+3 identification, permanent history |
| `modification` | Modification orders: irradiation, washing, aliquots, leukodepletion |
| `post-donation` | Post-donation information: risk windows, quarantine, donor letters |
| `discrepancy` | ABO/Rh discrepancy: pattern, ranked causes, safe components, SLA |
| `bacterial-screening` | Platelet bacterial screening: culture, quarantine/recall, 7-day shelf |

Run `uv run veinline <command> --help` for subcommands and
`uv run veinline <command> <subcommand> --help` for flags. User
guides live in `docs/`:

- `docs/donors-and-donations.md` — registration, assessment,
  deferrals, sessions, collection, reactions.
- `docs/components.md` — preparation, processing, expiry, trace.
- `docs/testing-and-release.md` — panels, release, lookback.
- `docs/inventory.md` — locations, stock, temperature.
- `docs/orders-and-dispatch.md` — hospital orders, allocation,
  crossmatch, issue, transport, returns.
- `docs/traceability.md` — recipients, transfusion records,
  vein-to-vein trace and lookback.
- `docs/rare-donors.md` — donor phenotyping, rare-donor registry,
  recruitment matching, typing coverage.
- `docs/genotyping.md` — molecular allele panels, predicted phenotype,
  variant flags, serology-vs-genotype discrepancies.
- `docs/haemovigilance.md` — adverse transfusion reactions,
  investigation, sibling-unit recall.
- `docs/apheresis.md` — machines, appointment booking rules,
  lifecycle, schedule, utilisation.
- `docs/quality.md` — nonconformances, CAPA, controlled documents,
  overdue chase, quality summary.
- `docs/reporting.md` — operational reports, wastage, stock cover,
  donor retention, turnaround, demand forecasting.
- `docs/backup-and-roles.md` — operator roles and enforcement,
  backup/verify/restore, registry export/import.
- `docs/billing.md` — price lists, hospital contracts, invoice
  generation with return credits, overdue chase, statements.
- `docs/recruitment.md` — donor recruitment campaigns, candidate
  selection, invitations, contact preferences, funnel progress.
- `docs/logistics.md` — mobile session vehicles, crew assignment,
  equipment checklist loading, route stops, departure readiness.
- `docs/routes.md` — distribution route optimisation: exact
  grid-Manhattan sequencing (nearest-neighbour + 2-opt), delivery
  windows, vehicle capacity, cold-chain leg budgets, minor-unit cost.
- `docs/consumables-and-equipment.md` — reagent lots, FEFO issue,
  waste/adjustments, par levels, calibration and maintenance.
- `docs/maintenance.md` — preventive/calibration schedules on exact
  class intervals, breakdown downtime with exact MTBF/MTTR and
  availability, spare-part reorder levels, service-contract
  response/visit compliance, fleet summary.
- `docs/lab-qc.md` — QC material lots, Westgard multirules, release
  blocking on rejection, Levey-Jennings chart statistics.
- `docs/screening.md` — donor screening questionnaire, versioned
  deferral rule catalogue, derived deferrals, screening history.
- `docs/transfers.md` — site stock targets, transfer suggestions,
  FEFO picking, transport-box dispatch, receipt reconciliation.
- `docs/competency.md` — competency definitions, staff records,
  training and assessment, authorisation check, training matrix,
  renewal chase.
- `docs/neonatal.md` — weight-based neonatal/paediatric volumes,
  irradiated/CMV-negative/fresh rules, dedicated single-donor
  aliquot sets, donor-exposure reporting.
- `docs/audit-cycles.md` — clinical audit topics and cycles, sampled
  cases, exact-fraction compliance, CAPA-linked action plans,
  re-audit comparison.
- `docs/stemcell.md` — cord blood banking, closed HLA panel, exact
  match grading and cell-dose search, reservation, release, discard.
- `docs/therapeutic.md` — therapeutic apheresis patients, exact
  plasma/red-cell exchange volumes, treatment courses, session
  recording, replacement units, adverse events.
- `docs/ferritin.md` — donor ferritin results, sex-specific
  iron status, interval adjustment, supplementation, trend and
  projected depletion, at-risk donors.
- `docs/iron-program.md` — donor iron programme enrolment criteria,
  exact 28-day dispensing packs, adherence, ferritin response,
  deferral-reduction effectiveness, minor-unit cost per donor.
- `docs/pbm.md` — patient blood management: pre-operative anaemia
  screening, iron therapy, tranexamic acid, cell salvage,
  restrictive/single-unit transfusion policy, bundle compliance.
- `docs/mtp.md` — massive transfusion protocol: ABC/shock-index
  activation, balanced 1:1:1 packs, adjuncts, lab targets, exact
  ratio compliance, wastage and returns.
- `docs/eqa.md` — external quality assessment schemes and
  distributions, blind samples, exact z-score classification,
  cumulative and persistent poor performance, corrective-action
  linkage.
- `docs/custody.md` — laboratory sample registration, custody
  transfers and gap detection, per-type acceptance criteria,
  aliquot derivation, retention and disposal.
- `docs/health.md` — read-only operational health check
  (ok/degraded/failed with exact reasons) and exact metrics snapshot.
- `docs/observability.md` — health verdicts, Prometheus exposition
  counted from the live database, and opt-in Sentry capture of
  unhandled exceptions.
- `docs/counselling.md` — donor notification triggers and deadlines,
  attempt escalation, counselling checklists, partner-notification
  tasks, overdue chase, exact completion rates.
- `docs/pathogen.md` — pathogen reduction treatment (amotosalen,
  riboflavin, methylene blue), exact dose and efficacy, quality
  checks, and release eligibility.
- `docs/accreditation.md` — standards catalogue and clause groups,
  evidence currency, assessment cycles with exact compliance
  scores, severity deadlines, overdue actions, readiness.
- `docs/hla-platelets.md` — HLA-matched platelet support: A/B
  typing, antibody specificities and exact PRA, CCI refractoriness,
  A/BU/BX/C/D donor grading, antigen-negative ranking.
- `docs/wastage.md` — root-caused wastage recording, exact rates by
  component/group/site/month, target-band breaches, root-cause
  Pareto, cost in minor units, and FEFO expiry-risk forecasting.
- `docs/reactions.md` — transfusion reaction workups: severity
  grading, imputability, lab checklists, TRALI/TACO discrimination,
  reporting deadlines, and exact rates per 1000 units.
- `docs/screening-algo.md` — donor infectious screening panel,
  repeat-reactive algorithm, confirmatory pathways, NAT minipool
  deconvolution, window-period residual risk, exact screening yield.
- `docs/haemoglobin.md` — haemoglobin variants and thalassaemia
  screening: exact MCV/MCH/Mentzer indices, indices-to-HPLC-to-
  confirmation algorithm, donor eligibility by variant,
  sickle-negative labelling for neonatal/exchange units, exact
  prevalence rates.
- `docs/inventory-opt.md` — exact par levels and reorder points,
  substitution-aware cover, FEFO policy simulation, shelf age and
  freshness index.
- `docs/forecast-adv.md` — additive Holt-Winters forecasting with
  exact seasonal indices, expanding-window backtesting (MAPE/sMAPE/
  bias), model selection, residual-variance intervals, and
  holiday/event adjustments.
- `docs/retention.md` — donor lifecycle states, exact cohort
  retention curves, four-factor lapse risk score, return after
  deferral, lifetime value, and reactivation campaign targeting.
- `docs/exchange.md` — red-cell exchange planning for sickle-cell
  patients: Nadler blood volume, exact fraction of cells remaining,
  HbS and haematocrit targets, sickle-negative phenotype-matched
  donor units, iron balance, and session target assessment.
- `docs/rostering.md` — workforce rostering: shifts with
  per-competency requirements, declared availability, exact
  working-time rules (weekly minutes, rest, night limits), named
  feasibility violations, exact coverage and fairness variance.
- `docs/rare-blood.md` — rare phenotype catalogue with exact
  frequencies (Rh-null, Bombay, Jr(a-)), rare-donor registry search
  by antigen profile, glycerolised frozen inventory,
  deglycerolisation thaw/wash quality checks with exact recovery,
  and the international request workflow.
- `docs/donor-safety.md` — donor adverse-event surveillance:
  taxonomy (vasovagal, haematoma, nerve injury, arterial puncture,
  citrate toxicity), evidence-derived severity/imputability,
  follow-up chase completion, and exact rates per 10,000 donations
  by type, site, and first-time/repeat donor with trend detection.
- `docs/appointments.md` — donor appointments and session planning:
  exact chair/staff capacity, slot grid, eligibility-interval
  booking rules, published no-show score, overbooking limit,
  waitlist promotion, and the reminder schedule.
- `docs/audit-dataset.md` — national transfusion audit dataset:
  fixed case definitions, weighted exact completeness scoring,
  cross-field validation, exact percentile/quartile benchmarking,
  and funnel-plot outlier flagging.
- `docs/cold-chain.md` — storage equipment IQ/OQ/PQ qualification
  with exact alarm margins, temperature mapping statistics and mean
  kinetic temperature, degree-hour excursion impact, and seasonal
  requalification.
- `docs/sla.md` — hospital service level agreements under billing
  contracts: per-urgency delivery windows, exact fill and on-time
  rates measured from real orders and issues, breach detection,
  minor-unit service credits, and the monthly scorecard.
- `docs/component-qc.md` — component quality-control sampling
  against exact specification limits (volume, haemoglobin content,
  haematocrit, platelet and leucocyte counts, pH), the 1%-or-4
  monthly sampling rule, 75%/90% pass-rate criteria, and Cp/Cpk
  process capability.
- `docs/eligibility-adv.md` — advanced donor eligibility: named
  medication washout windows, malaria travel risk by region and
  stay, body-art setting, pregnancy/breastfeeding intervals,
  cardiovascular criteria, and exact IRA questionnaire scoring.
- `docs/committee.md` — hospital transfusion committee meetings
  on an exact calendar cadence, standing agenda completeness,
  KPI pack (wastage, C/T ratio, single-unit rate), and action
  ageing, escalation and exact closure rates.
- `docs/donor-panel.md` — typed donor panel management: enrolment
  depth floor, per-antigen exact coverage against panel-size and
  negative-count targets, recruitment need at observed yield,
  retention and activity, and weighted search readiness.
- `docs/fractionation.md` — plasma for fractionation: recovered vs
  source classification, freeze grades, viral-marker gating, exact
  pool assembly against target, the 60-day inventory hold, frozen
  shipment to a fractionator, exact product-yield recovery, and
  lookback recall of a reactive pool.
- `docs/capacity.md` — donor centre capacity planning: exact
  chair/bed throughput with turnaround, staff-to-station ratios,
  demand-versus-capacity gap as exact fractions, bottleneck
  identification, and extra-session/extended-hours scenarios with
  exact yield gain.
- `docs/shortage.md` — blood shortage playbook: exact days of
  cover per component/group cell, green/amber/red thresholds,
  escalation and hysteresis de-escalation, prescribed appeals,
  transfers, hospital communication log, and elective triage.
- `docs/recall-campaigns.md` — targeted donor recall campaigns:
  exact group/antigen/lapsed segment selection, channel mix and
  planned minor-unit cost, response/booking/donation conversion,
  cost per usable unit, pacing against daily booking capacity,
  projections, and named stop rules.
- `docs/thresholds.md` — transfusion threshold decision support:
  exact haemoglobin thresholds by indication (restrictive 70,
  cardiac 80, ACS 80–90 consider band), platelet thresholds by
  procedure, plasma INR and fibrinogen triggers, single-unit
  policy, reassessment windows, override justification capture,
  and appropriateness classification.
- `docs/site-eval.md` — donor session site evaluation: exact
  access/space/power/parking/catchment scoring, yield history and
  cost per donation in minor units, keep/relocate/drop reason
  codes, trial-session adopt/extend/reject verdicts, and ranking
  of each site's latest evaluation.
- `docs/consent.md` — donor consent management: eight scopes
  (donation, testing, research, contact channels, data sharing) on
  versioned forms, expiry and renewal windows, exact required
  coverage, withdrawal effects per scope, and re-consent triggers.
- `docs/remote-issue.md` — remote blood fridge issue: exact par
  levels per stocked group, electronic crossmatch eligibility and
  O- preservation, temperature excursion and quarantine rules,
  replenishment triggers and urgency, and exact wastage fractions.
- `docs/autologous.md` — autologous predeposit: latest-first weekly
  schedule ending 72 hours before surgery, haemoglobin gate,
  terminal no-crossover unit exits, and postponed-surgery reserve
  shortfall.
- `docs/directed.md` — directed donations: allogeneic deferral
  honoured for relatives, mandatory irradiation of cellular
  components, confidential unit exclusion, and no release to
  general inventory.
- `docs/administration.md` — bedside transfusion administration:
  consent and indication on the prescription, two-person identity
  check blocking the start, infusion and maximum-duration clocks,
  scheduled vitals judged against baseline, and exact volume and
  wastage accounting.
- `docs/antibody.md` — red-cell antibody investigation: dosage-aware
  rule-out, 3+3 identification with exact Fisher p-values, and the
  permanent historical record that survives a negative screen.
- `docs/modification.md` — component modification orders: segregated
  approval, exact dose/volume parameters, expiry caps per type,
  paediatric aliquot children with exact residual arithmetic, and
  leukodepletion residual counts.
- `docs/post-donation.md` — post-donation information: category
  risk windows, component quarantine and hospital/lookback
  dispositions, triage and same-day hospital-notice SLAs, and
  donor notification letters that carry no patient data.
- `docs/discrepancy.md` — ABO/Rh discrepancy resolution: forward
  and reverse grades classified, causes ranked, no group assigned
  until resolved or historical-plus-forward agree, group O red
  cells and AB plasma while unresolved, and the priority SLA.
- `docs/bacterial-screening.md` — platelet bacterial screening:
  24-hour sampling rule, aerobic/anaerobic bottles,
  negative-to-date release, positive-signal quarantine with sibling
  recall/lookback, true/false-positive classification, earned
  5-to-7-day shelf extension, exact rates per 10,000.

## Configuration

There is no config-file configuration, and exactly one environment
variable: `VEINLINE_SENTRY_DSN` opts in to Sentry capture of
unhandled exceptions (unset or blank disables it entirely; see
`docs/observability.md` and `.env.example`, which documents only
that variable — Veinline does not load a `.env` file itself). The
database path is the `--db` flag; clinical thresholds are policy
objects in code (`EligibilityPolicy`), injected rather than read from
the environment, so clinical behaviour is identical on every machine.
The database file and its WAL sidecars are created owner-only
(`0600`).

## Exit codes

Exit codes are stable and safe to script against:

- `0` — answered (including "compatible" and empty lists).
- `1` — negative or partial answer. The command ran and the answer is
  "no", "short", or "needs attention": an incompatible crossmatch, an
  incomplete testing panel, a stock shortage or allocation shortfall,
  a temperature excursion, a refused return, a recall or lookback
  finding units still in stock or already issued, a forecast or
  capacity plan below target, a failed backup verification, a role
  permission denial, a quality, audit, EQA, or accreditation finding,
  a breached SLA or overdue case, an unresolved antibody panel or
  blood-group discrepancy, a bedside check that does not pass, or any
  per-area summary whose standing is amber, red, breached, or
  otherwise flagged in its own guide under `docs/`. The verdict line
  and the record fields say exactly which condition fired.
- `2` — unusable input or environment: unknown identifiers, invalid
  values, missing `--actor`, unreadable database, a failed
  health check, a malformed `VEINLINE_SENTRY_DSN`, or an unexpected
  internal error (`internal_error`, captured to Sentry when opted in). The error line
  carries a stable machine-readable code, for example
  `error [donor_not_found]: ...`.

Invalid input is never silently clamped, defaulted, or skipped.

## Design

- SQLite storage, one transaction boundary per multi-row write,
  database files created `0600`.
- Typed errors with stable codes.
- Compatibility derived from antigen/antibody rules, not a hand-typed
  table.
- Every mutation requires a non-blank `--actor` and writes an audit
  row in the same transaction.

See `docs/architecture.md` for the layering, `SECURITY.md` for the
security model, and `CONTRIBUTING.md` for the development gates.

## Operations

The database is a single SQLite file (WAL mode, created `0600`).
Back it up with the built-in verified backup command rather than
copying the file while writers are active:

```sh
uv run veinline --db veinline.db --actor ops backup create backup.db
uv run veinline --db veinline.db backup verify backup.db
```

A container image is provided for sites that prefer not to install
Python tooling on the workstation. The database lives on a volume;
the container itself is stateless and runs as a non-root user:

```sh
docker build -t veinline .
docker run --rm -v veinline-data:/data veinline donor list
```

`docker-compose.yml` wraps the same image for sites that prefer
Compose. Veinline is a one-shot CLI, so each service runs one
command against the database on the `veinline-data` volume and exits
with that command's exit code; an `init` service creates/migrates
the database first, and the containers are read-only apart from the
volume:

```sh
docker compose run --rm metrics
docker compose run --rm health
docker compose run --rm veinline donor list
```

`metrics` prints the JSON health counts and exits `0`. `health`
exits `1` (degraded) on a fresh database until the first backup is
recorded — that is the check doing its job, not a Compose failure.
Record one into the volume, then health passes:

```sh
docker compose run --rm veinline --actor ops backup create /data/backup.db
docker compose run --rm health
```

Schema migrations are append-only and run automatically on open;
opening a database written by a newer build is refused with a typed
error instead of guessing. Every mutation is attributable: the
`--actor` value and an audit row are written in the same transaction
as the change itself, so the audit trail cannot drift from the data.

Monitor the service with the read-only health verdict and
Prometheus exposition, both computed from the live database file;
schedule them (cron/systemd timer) and alert on a non-zero health
exit or feed the exposition to a textfile collector/Pushgateway —
Veinline is a one-shot CLI with no scrape endpoint of its own. Set
`VEINLINE_SENTRY_DSN` to capture unhandled exceptions in Sentry
(scrubbed of frame variables, argv, and breadcrumbs); coded domain
errors are answers and are never captured. Full details in
`docs/observability.md`.

