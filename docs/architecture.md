# Architecture

Veinline is layered so that clinical rules can be tested without a
database and the database can be tested without a terminal:

1. **Domain** (`blood.py`, `donors.py`) — pure rules: compatibility
   derived from antigen/antibody logic, eligibility as a function of
   donor facts, policy, and date. No I/O, no environment access.
2. **Store** (`store.py`) — SQLite persistence. Append-only migrations,
   one transaction boundary per multi-row write (`BEGIN IMMEDIATE`,
   nested calls join the outer transaction), bound parameters for every
   value, and an audit row written in the same transaction as each
   mutation. Database files are created `0600`.
3. **CLI** (`cli.py`) — parse, call, format. Text or JSON output and a
   stable exit-code contract: `0` answered, `1` negative or partial
   answer, `2` unusable input or environment.

Errors are typed (`errors.py`) with stable machine-readable codes.
Invalid input is never silently clamped, corrected, defaulted, or
skipped: unknown blood groups, blank actors, implausible weights, and
deferrals without reasons all fail loudly.

Configuration is injected as policy objects (for example
`EligibilityPolicy`) rather than read from the environment inside the
domain layer, so a service can tighten thresholds without code changes
and tests can pin exact behaviour.
