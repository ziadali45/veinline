# Security

Veinline stores donor health records, so the defaults are conservative:

- Database files are created with `0600` permissions and the
  application never widens them.
- Every mutation requires a non-blank `--actor`, recorded in an audit
  log inside the same transaction as the change. The actor is
  attribution, not authentication: Veinline is a single-operator CLI
  and relies on operating-system account security for access control.
  Do not expose the database file to shared accounts and treat anyone
  who can run the CLI against it as a trusted operator.
- All SQL values are bound parameters; identifiers come only from
  closed allowlists in code.
- Secrets are read from the environment only and are never written to
  the database, logs, or audit trail. There are no credentials in the
  repository; `.env` files are git-ignored and a hygiene test fails if
  one is ever tracked.
- Dependencies are pinned in `uv.lock`, installed in CI with
  `uv sync --locked`, audited with `pip-audit`, and kept current by
  Dependabot.

Report suspected vulnerabilities privately to the maintainer rather
than in a public issue.
