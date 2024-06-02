# Changelog

All notable changes to Veinline are recorded here. The format follows
Keep a Changelog and versions follow Semantic Versioning.

## [Unreleased]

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
