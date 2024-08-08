# Changelog

All notable changes to Veinline are recorded here. The format follows
Keep a Changelog and versions follow Semantic Versioning.

## [Unreleased]

## [0.2.0] - 2024-12-24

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

## [0.1.0] - 2024-12-24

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
