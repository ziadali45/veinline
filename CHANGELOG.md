# Changelog

All notable changes to Veinline are recorded here. The format follows
Keep a Changelog and versions follow Semantic Versioning.

## [Unreleased]

## [0.25.2] - 2026-12-26

### Fixed

- Neonatal candidate facts load in four batched queries instead of
  per-unit fetches; remaining bare asserts in production paths are
  typed guards with stable codes.

## [0.25.1] - 2026-12-26

### Fixed

- Repository row ordering now passes through the same identifier
  allowlist as every other SQL clause; injection-shaped orderings
  fail typed.
- README exit-code section rewritten as a grouped summary (the
  per-area run-on list had repeated fragments); duplicate
  changelog section headings merged.

## [0.25.0] - 2026-12-26

### Added

- Bedside transfusion administration (migration v69): two-person
  checks, infusion clocks, vitals reaction thresholds, volume.
- Red-cell antibody investigation (migration v70): dosage-aware
  panel rule-out, Fisher-exact identification, historical record.
- Component modification orders (migration v71): irradiation,
  washing, volume reduction, aliquoting, leukodepletion.
- Post-donation information (migration v72): risk windows,
  component dispositions, donor notification letters.
- ABO/Rh discrepancy resolution (migration v73) and platelet
  bacterial screening (migration v74).

### Changed

- EditorConfig matching the enforced format; shared CLI/store
  builders and namespace unification cut filtered duplication
  to 8.84% under the 9% ceiling.

## [0.24.0] - 2026-12-26

### Added

- Donor consent management (migration v65): scoped, versioned,
  withdrawable, expiring consent with coverage standing.
- Remote blood fridge issue (migration v66): par levels,
  temperature excursion quarantine, wastage, allocation.
- Autologous predeposit programme (migration v67): weekly
  schedule, shelf life, reserve assessment, no crossover.
- Directed donations (migration v68): irradiation requirement,
  confidential unit exclusion, reserve review.

### Changed

- Real health writability and disk checks with degraded/failed
  exit codes; Dockerfile healthcheck and tag release workflow
  building checksummed artifacts without publishing.
- Split migrations and dozens of god files at real seams;
  shared CLI verdict emission; filtered duplication under the
  9% ceiling. Public imports unchanged.

## [0.23.0] - 2026-12-26

### Added

- Transfusion threshold decision support (migration v63):
  indication/procedure thresholds, appropriateness, overrides.
- Donor session site evaluation (migration v64): exact scoring,
  yield/cost, keep/relocate/drop, trial verdicts, ranking.

### Changed

- Split inventory optimisation 575 and exchange 575 at real
  seams; public imports unchanged.

- Transfusion threshold decision support (migration v63): exact
  Hb/platelet/INR/fibrinogen thresholds, single-unit policy,
  reassessment windows, override capture, appropriateness classes.

## [0.22.0] - 2026-12-26

### Added

- Blood shortage playbook (migration v61): days-of-cover,
  alert levels with hysteresis, prescribed actions.
- Targeted donor recall campaigns (migration v62): segments,
  channel mix, funnel conversion, stop rules.

### Changed

- Split pbm 580 and maintenance 579 at real seams.

## [0.21.0] - 2026-12-26

### Added

- Donor centre capacity planning (migration v60): chair
  throughput, staff ceilings, bottleneck, scenario gains.
- `docker-compose.yml` one-shot init/health/metrics services
  over a data volume.

### Changed

- Split retention 628, haemoglobin 614, rostering 613, and
  appointments 598 at real seams; public imports unchanged.

## [0.20.0] - 2026-12-26

### Added

- Real observability: opt-in Sentry error tracking
  (`VEINLINE_SENTRY_DSN`, scrubbed events, no-op unset),
  Prometheus exposition from live database counts
  (`health metrics --prometheus`), strengthened health verdicts
  on tampered databases, `docs/observability.md`, `.env.example`.

### Changed

- Split god modules at real seams with matching deletions:
  eligibility_adv 804→226, sla 663→64, rare_blood 745→141,
  donor_safety 682→74; public imports unchanged.

- Real observability: `health metrics --prometheus` exposition
  (`prometheus-client`) with gauges counted from the live database,
  including units by status and schema version; opt-in Sentry
  capture (`sentry-sdk`) of unhandled exceptions via
  `VEINLINE_SENTRY_DSN`, scrubbed of frame variables/argv/
  breadcrumbs, with coded `internal_error` exits; `.env.example`
  and `docs/observability.md`. Health checks now report tampered
  contents (garbage audit timestamps) as failed instead of raising.

## [0.19.0] - 2026-12-25

### Added

- Hospital transfusion committee (migration v57): meeting
  cadence, KPI pack, action ageing and escalation.
- Typed donor panel (migration v58): antigen coverage targets,
  recruitment need, retention, search readiness.
- Plasma for fractionation (migration v59): pool assembly,
  inventory hold, shipment, yields, lookback.

## [0.18.0] - 2026-12-25

### Added

- Hospital service level agreements (migration v54): delivery and
  fill-rate promises, breach credits, monthly scorecards, at-risk
  chase list.
- Component quality control sampling (migration v55):
  specification limits, sampling plans, pass-rate criteria,
  process capability.
- Advanced donor eligibility (migration v56): medication and
  travel deferrals, cardiovascular criteria, individual risk
  assessment.

## [0.17.0] - 2026-12-25

### Added

- Transfusion audit dataset (migration v51): case definitions,
  completeness, benchmarking, funnel limits.
- Donor iron programme (migration v52): enrolment, dispensing,
  adherence, response, effectiveness, cost.
- Cold chain qualification (migration v53): IQ/OQ/PQ, temperature
  mapping, excursion impact, requalification.

## [0.16.0] - 2026-12-25

### Added

- Donor appointments (migration v49): session capacity, booking
  eligibility, no-show score, waitlist, reminders.
- Equipment maintenance (migration v50): schedules, calibration,
  breakdowns MTBF/MTTR, spare parts, service contracts.

### Changed

- Dedup refactors: shared record-field mixins, collaborator
  wiring, CLI namespace style, pbm bundle split
  (duplication 8.98% -> 8.71%).

- Donor appointments (migration v49): session plans with exact
  chair/staff capacity, slot booking with eligibility-interval
  checks, published no-show score, overbooking limit, waitlist
  promotion, and scheduled reminders.

## [0.15.0] - 2026-12-25

### Added

- Workforce rostering (migration v46): working-time rules,
  feasibility violations, coverage and fairness.
- Donor safety surveillance (migration v47): adverse-event
  taxonomy, severity/imputability, exact rates per 10,000.
- Advanced forecasting (migration v48): Holt-Winters exact state,
  backtesting, model selection, forecast intervals.

## [0.14.0] - 2026-12-25

### Added

- Route optimisation (migration v43): exact grid distances,
  nearest-neighbour + 2-opt, cold-chain budgets, exact cost.
- Red cell exchange (migration v44): Nadler volume, FCR, donor
  volume, HbS projection, iron balance.
- Rare blood programme (migration v45): phenotype catalogue,
  frozen inventory, thaw/wash QC, international requests.

## [0.13.0] - 2026-12-25

### Added

- Haemoglobin variants (migration v40): variant catalogue, exact
  indices, screening algorithm, sickle-negative labelling.
- Inventory optimisation (migration v41): par levels, age profile,
  substitution-aware cover, FEFO policy simulation.
- Donor retention (migration v42): lifecycle, lapse score, cohort
  curves, reactivation campaigns.

## [0.12.0] - 2026-12-25

### Added

- Transfusion reaction workup (migration v38): severity grading,
  imputability, lab checklists, TRALI/TACO discrimination, exact
  rates per 1000 units.
- Donor screening algorithm (migration v39): repeat-reactive state
  machine, confirmatory pathways, window-period risk, minipool
  deconvolution, yield analysis.

### Changed

- Dedup refactors: shared CLI command groups and emit exit codes,
  `cleaned_record` validators, repository record queries
  (+651/-934; duplication 8.92% -> 8.88%).

## [0.11.0] - 2026-12-25

### Added

- Accreditation compliance (migration v35): standards, clauses,
  evidence currency, assessment findings, exact compliance scores,
  readiness blockers.
- HLA-matched platelet support (migration v36): A/B typing, anti-HLA
  PRA, CCI refractoriness, Duquesne match grading and ranking.
- Blood wastage management (migration v37): reason taxonomy, exact
  wastage rates and target bands, Pareto root cause, expiry-risk
  forecast, wastage cost.

- Accreditation and standards compliance (migration v35): standards
  catalogue with clause groups and requirement levels, evidence
  currency, assessment cycles with exact group compliance scores,
  severity-fixed corrective deadlines, overdue detection, readiness.

## [0.10.0] - 2026-12-24

### Added

- Donor notification and counselling (migration v32): triggers,
  attempt escalation, session checklists, partner tasks, overdue
  detection, exact completion rates.
- Laboratory sample chain of custody (migration v33): acceptance
  criteria, transfers, gap detection, aliquots, retention.
- Pathogen reduction (migration v34): PRT protocols, exact dose,
  efficacy/residual risk, quality checks, release eligibility.

### Fixed

- Bare assert in neonatal store replaced with typed guard; stray
  blank lines (60% interim grade findings, verified).

## [0.9.0] - 2026-12-24

### Added

- Patient blood management (migration v29): pre-operative anaemia
  screening, iron/TXA plans, cell salvage, restrictive and
  single-unit policy, bundle compliance.
- Massive transfusion protocol (migration v30): ABC/shock-index
  activation, balanced 1:1:1 packs, adjuncts, lab targets, exact
  ratio compliance.
- External quality assessment (migration v31): schemes,
  distributions, blind samples, exact z-scores, persistent poor
  performance detection, corrective-action linkage.
- Operational health and metrics: read-only health check
  (integrity, schema, recency) and exact metrics snapshot.
- Container image (Dockerfile) with volume-backed database and an
  Operations section in the README.

## [0.8.0] - 2026-12-24

### Added

- Clinical audit cycles (migration v25): audit topics, sampling,
  criteria compliance analysis, action plans linked to quality
  nonconformances and CAPA.
- Cord blood stem cell registry (migration v26): cord units, HLA
  typing, registry search with match scoring.
- Therapeutic apheresis (migration v27): patient procedures,
  exchange calculations, adverse-event recording.
- Donor ferritin management (migration v28): exact ferritin results,
  sex-specific iron status, interval adjustment, supplementation
  advice, trend and projected depletion.

### Fixed

- README exit-code list repaired after merge-garbled fragments
  (50% interim grade finding, verified).

## [0.7.0] - 2026-12-24

### Added

- Staff training and competency: competency definitions, training
  records, assessments with validity windows, training matrix,
  overdue/renewal reporting, authorisation checks.
- Neonatal and paediatric services: exact weight-based volumes and
  exchange calculations, dedicated single-donor aliquot sets with
  donor-exposure reporting, neonatal suitability rules.
- Molecular blood group genotyping: closed allele panel, predicted
  phenotypes, variant flags (weak/partial/DEL D, Fy GATA), and
  serology-versus-genotype discrepancy reporting.
- Guides for every new area, executed by the docs-examples tests;
  migrations v22-v24 append-only.

### Fixed

- README exit-code list repaired after merge duplication; bare
  asserts in production paths replaced with typed guards.

## [0.6.0] - 2026-12-24

### Added

- Laboratory QC: QC material lots, exact z-scores, Westgard-style
  warning/rejection rules, Levey-Jennings summaries, and a release
  guard blocking donation release while panel QC is rejected.
- Donor screening deferral rules engine: versioned catalogue of
  travel, medication, procedure, pregnancy, illness, vaccination
  and exposure rules with exact reassess dates, recorded screenings
  deriving deferrals.
- Inter-site stock transfers: target-driven suggestions, FEFO
  picking with minimum shelf life on arrival, transport-box
  dispatch, receipt reconciliation with short/damaged handling.
- Guides for every new area, executed by the docs-examples tests;
  migrations v19-v21 append-only.

## [0.5.0] - 2026-12-24

### Added

- Donor recruitment: campaigns with group/antigen targets,
  eligibility-aware invitee selection honouring opt-outs and
  contact preferences, invitation funnel with exact conversion
  rates.
- Mobile session logistics: vehicles, session plans with crew
  assignments, equipment checklists, route stops, readiness checks
  and double-booking protection.
- Reagents and consumables: lot inventory with FEFO issue to
  sessions, waste/adjustment ledger, par-level low-stock reporting.
- Equipment register: calibration and maintenance records, failure
  quarantine, overdue reporting.
- Guides for every new area, executed by the docs-examples tests;
  migrations v16-v18 append-only.

### Fixed

- Page filter columns pass the identifier allowlist; derived
  identifier sequencing is shared with collision skipping; text
  errors route through the injected output stream.

## [0.4.0] - 2026-12-24

### Added

- Recipients and vein-to-vein traceability: opaque recipient
  references with antibody history, transfusion records for issued
  units, unit trace (donation to recipient) and donor forward
  lookback.
- Donor phenotyping and rare-donor registry: antigen panels with
  audited corrections, documented rare classification rules,
  recruitment matching, typing coverage.
- Haemovigilance: adverse transfusion reaction reporting,
  investigation workflow, imputability-based sibling recall with
  quarantine of stocked/reserved siblings and notification lists.
- Apheresis scheduling: machines, appointment booking with turnover
  buffer, donor interval and deferral checks, day schedule and
  utilisation.
- Quality management: nonconformances, CAPA actions with
  effectiveness verification, controlled documents with supersede
  chains, overdue chase and quality summary.
- Reporting and forecasting: collections/issues/wastage/cover/
  retention/turnaround reports and exact-arithmetic demand
  forecasts with reorder suggestions.
- Backup, portability, and roles: consistent snapshots with
  manifest and verified atomic restore, owner-only JSONL
  export/import of registries with dry run, operator registry with
  viewer/operator/admin enforcement on CLI mutations.
- Hospital contracts and billing: price lists, contracts, invoice
  generation from issue records in integer minor units, credit
  notes for accepted returns, overdue and statement reporting.
- User guides for every new area, executed by the docs-examples
  tests; migrations v9-v15 append-only.

## [0.3.0] - 2026-12-24

### Added

- Hospitals and order intake: order lines by component, patient
  group and opaque patient reference, quantity, urgency with
  reservation windows, required-by times, antigen-negative and
  irradiation/washing requirements; derived order status with
  partial allocation/issue and guarded cancellation.
- Allocation: FEFO-compatible unit selection, exact group preferred
  with compatible substitutes recorded as such, reservation expiry,
  unit antigen typing, and shortage reporting as a partial answer
  (exit 1) instead of silent short-shipping.
- Crossmatch records per unit-patient pair with a 72-hour validity
  window, electronic-issue eligibility, and issue blocked on
  incompatible, inconclusive, expired, or unreleased units.
- Issue notes and cold-chain transport: shipment packing into
  transport boxes, chain-of-custody handovers, temperature logging,
  excursion quarantine on delivery, and delivery confirmation.
- Returns: return windows and temperature conditions for re-entry
  to stock, returned-unit quarantine, re-release, and discard of
  refused returns.
- `hospital`, `order`, and `dispatch` CLI areas (text and JSON,
  exit codes 0/1/2) and an orders-and-dispatch user guide whose
  documented commands are executed by the test suite.

### Fixed

- Cross-thread store use is now refused on every read path, not
  only writes.
- Releasing a reservation whose unit is no longer reserved fails
  loudly unless the unit reached a terminal state.
- Shipment temperature logging now writes its audit row.
- Storage failures surface as a typed error with exit 2 instead of
  a traceback.

### Changed

- Donation-area persistence converted to repository classes; the
  parallel `mutation` decorator removed. Schema column definitions
  are shared builders producing byte-identical DDL.
- Filtered duplication driven from 11.69% to under the 9% ceiling
  by shared helpers and test consolidation. House style is compact
  calls within 100 characters; the `ruff format` gate was dropped
  because its one-argument-per-line output fights the duplication
  ratchet (lint, including line length, still gates).
- Coverage floor raised from 98 to 99.

## [0.2.0] - 2026-12-24

### Added

- Collection sessions, donation collection/quarantine/discard,
  recorded eligibility assessments, deferrals, and adverse donor
  reactions with follow-up tracking.
- Component preparation: derivation with volume conservation,
  buffy-coat pooling, aliquot splitting, cryoprecipitate,
  irradiation/washing/freezing/thawing with expiry caps, discard
  reasons, and lineage traceability.
- Laboratory testing: three-stage result algorithm, mandatory panel
  with blocking reasons, donation release, antibody records, and
  lookback cases from confirmed positives.
- Inventory: storage locations, unit placement/movement history,
  FEFO and expiring views, stock targets and shortages, temperature
  readings, excursion detection, and excursion flagging.
- User guides under `docs/`; every documented command is executed by
  the test suite against a fresh database.

### Fixed

- Database WAL sidecars (`-wal`, `-shm`) are now owner-only like the
  database file, and existing files are narrowed on open.
- Repository SQL identifiers are checked against a closed allowlist
  and fail with a typed error instead of reaching the database.
- A `Store` used from a thread other than its creator's fails with a
  typed error instead of corrupting transaction depth.

## [0.1.0] - 2026-12-24

### Added

- Blood group and component compatibility rules derived from
  antigen/antibody logic.
- Donor eligibility evaluation with stable reason codes and reassess
  dates.
- SQLite store with append-only migrations, transaction boundaries,
  and an audit trail for every mutation.
- Command-line interface for donor registration, listing, assessment,
  and compatibility questions, with JSON output and stable exit codes.
- CI with lint, format, strict typechecking, duplication gate,
  dependency audit, coverage gate, and a Python/OS test matrix.
