# Donor consent

`consent` records what each donor has actually agreed to, scope by
scope — never one blanket yes. The eight scopes are `donation`,
`testing`, `research`, the four contact channels (`contact_email`,
`contact_sms`, `contact_phone`, `contact_post`), and
`data_sharing`. Each scope is granted on the current version of its
own form (donation and testing are at v4, contact at v3, research
and data sharing at v2) for a fixed validity: 1,095 days for
donation and testing, 1,825 for research, 730 for contact and data
sharing. `expires_on` is the first uncovered day. Granting on a
superseded or unpublished form version, or before the form takes
effect, exits `2` and stores nothing.

Required coverage is exact: donation, testing, and at least one
contact channel are the three required groups, so a donor with
testing and email consent stands at `2/3`, and silence on research
or data sharing is a choice, not a gap. `scope_coverage` reports
covered scopes over all eight (`3/8` below) alongside. Donation,
research, and data sharing each need covered testing consent first
— donated blood is always safety-tested — so granting donation
before testing exits `1` with `prerequisite_consent_missing`.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 consent grant D-1 --id CG-T --scope testing --at 2026-12-26T09:00 # exit 1
uv run veinline --db service.db --actor nurse-1 consent grant D-1 --id CG-D --scope donation --at 2026-12-26T09:05 # exit 1
uv run veinline --db service.db --actor nurse-1 consent grant D-1 --id CG-E --scope contact_email --method online --at 2026-12-26T09:10
uv run veinline --db service.db --actor nurse-1 consent grant D-1 --id CG-R --scope research --at 2026-12-26T09:15
```

Every command exits `1` while a required-coverage gap stands in
what it reports, with the full payload either way: per-scope status
(`missing`, `active`, `expiring_soon`, `expired`, `withdrawn`,
`superseded_form`, `suspended`), form versions, expiry and days to
expiry, named `coverage_gaps`, and `reconsent_triggers`. A second
grant for a live scope exits `1` (`duplicate_active_consent`) until
its renewal window opens 90 days before expiry; renewal, re-grant
after withdrawal or expiry, and re-consent after a form
supersession are all new grant rows, never edits.

## Withdrawal effects

Withdrawing names its exact effects. Donation stops future
donations, cancels pending appointments, and quarantines unissued
components for review. Testing stops non-mandatory testing,
suspends donation consent (restoring testing restores it), blocks
component release pending review, and retains mandatory safety
results. Research stops new research use and excludes the donor
from future extracts, with anonymised aggregates retained. Each
contact channel stops recruitment on that channel while safety
notice by letter is retained. Data sharing stops external sharing
and revokes pending extracts, with already-shared anonymised data
retained. Withdrawing research below keeps required coverage at
`1`, so it exits `0`; withdrawing testing suspends donation and
exits `1` at `1/3`.

```bash
uv run veinline --db service.db --actor nurse-1 consent withdraw D-1 --id CW-R --scope research --reason "donor request" --at 2027-02-01T09:00
uv run veinline --db service.db consent summary D-1 --on 2027-02-01
uv run veinline --db service.db --actor nurse-1 consent withdraw D-1 --id CW-T --scope testing --reason "donor request" --at 2027-02-02T09:00 # exit 1
```

## Summary, expiry, and re-consent

`summary` with a donor answers that donor's standing on `--on`
(default today); without one it aggregates the registered page:
fully covered and gap donors, exact mean required coverage,
per-scope coverage fractions, scopes expiring inside their renewal
window, and every re-consent trigger standing. Triggers are
`initial_consent_required`, `contact_channel_required`,
`reconsent_after_withdrawal`, `renewal_after_expiry`,
`form_version_superseded`, `renewal_window_open`, and
`prerequisite_consent_missing`. On 2028-12-25 the email consent
above has expired (730 days from 2026-12-26), so the summary exits
`1` naming `contact_channel_missing` among its gaps. An unknown
donor exits `1` with `donor_not_found`; malformed input and a
missing `--actor` exit `2`. Every grant and withdrawal is audited
with its actor, effects, and the coverage it left behind.

```bash
uv run veinline --db service.db consent summary --on 2027-02-02 # exit 1
uv run veinline --db service.db consent summary D-1 --on 2028-12-25 # exit 1
```
