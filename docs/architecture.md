# Architecture

Veinline is layered so that clinical rules can be tested without a
database and the database can be tested without a terminal:

1. **Domain** — pure rules, no I/O, no environment access:
   `blood.py` (compatibility derived from antigen/antibody logic),
   `donors.py` (eligibility as a function of donor facts, policy, and
   date), `sessions.py`, `donations.py`, `deferrals.py`,
   `reactions.py`, `components.py` and `preparation.py` (derivation,
   pooling, splitting, processing expiry caps), `testing.py` (the
   three-stage result algorithm and panel rules), `locations.py`,
   `placement.py`, `stock.py`, `temperature.py` (excursion runs),
   `orders.py` (hospital orders and derived fulfilment status),
   `allocation.py` (exact-first FEFO selection and substitution),
   `crossmatch.py` (sample validity and electronic issue), and
   `transport.py` (shipment lifecycle, transport temperature
   assessment, and return decisions).
2. **Persistence** — `store.py` owns the SQLite connection,
   append-only migrations (`migrations.py`), one transaction boundary
   per multi-row write (`BEGIN IMMEDIATE`, nested calls join the
   outer transaction), and owner-only file permissions including WAL
   sidecars. Area repositories (`*_store.py`, `component_records.py`)
   share the audited-write contract on the `Repository` base:
   non-blank actor, aware timestamps, audit row in the same
   transaction. SQL values are always bound parameters; the few
   interpolated identifiers come from a closed allowlist in
   `repository.py`. `records.py` is the single dataclass-to-row/JSON
   conversion (`render_values` / `from_row`), so a new field cannot
   silently go missing from storage or output.
3. **CLI** (`cli/`) — one module per command area, each exporting an
   explicit area contract (`DbArea` or `PureArea`) that the
   dispatcher registers. Parse, call, format: text or JSON output
   and a stable exit-code contract — `0` answered, `1` negative or
   partial answer, `2` unusable input or environment.

Errors are typed (`errors.py`, raised through `failures.py`) with
stable machine-readable codes. Invalid input is never silently
clamped, corrected, defaulted, or skipped: unknown blood groups,
blank actors, implausible weights, and deferrals without reasons all
fail loudly.

Configuration is injected as policy objects (for example
`EligibilityPolicy`) rather than read from the environment inside the
domain layer, so a service can tighten thresholds without code
changes and tests can pin exact behaviour. The application reads
exactly one environment variable, `VEINLINE_SENTRY_DSN`, at the CLI
boundary only (`observability.py`), to opt in to Sentry capture of
unhandled exceptions; the domain layer stays environment-free.

Quality gates run in CI and locally: ruff lint, mypy
strict on `src/veinline`, pytest with branch coverage, a duplication
ratchet (`scripts/duplication.py`, ceiling only ever moves down),
dependency audit, and a Python/OS test matrix. Documented commands
in the README and user guides are executed by
`tests/test_docs_examples.py`, so the docs cannot drift from the
parser.
