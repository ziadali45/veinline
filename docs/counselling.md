# Donor notification and counselling

Some results create a duty to tell the donor: a confirmed positive, an
incidental finding, a deficient ferritin, or a deferral. Veinline
opens a notification for each duty and only calls it complete when the
donor has actually been told, counselled where the trigger requires
it, and any partner-notification tasks are resolved. Incomplete or
overdue answers exit `1` with the payload still printed.

## Triggers and deadlines

| Trigger             | Tell within | Contact required | Counselling | Referral | Partner tasks |
| ------------------- | ----------- | ---------------- | ----------- | -------- | ------------- |
| `confirmed_positive` | 7 days     | yes              | yes         | yes      | yes           |
| `incidental_finding` | 30 days    | yes              | yes         | yes      | no            |
| `ferritin_deficient` | 30 days    | no               | yes         | no       | no            |
| `deferral`           | 14 days    | no               | no          | no       | no            |

The deadline is derived from the trigger date, never supplied. The
due date itself is still in time; a notification is overdue from the
day after. A donor who declines contact closes the chase, but a donor
who cannot be reached stays overdue for a supervisor decision.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 counselling notify --id N-1 --donor D-1 --trigger confirmed_positive --ref HIV --triggered-on 2026-12-01 # exit 1
```

## Attempts and escalation

At most five attempts are recorded. Retries wait an exact delay —
2 days after the first failure, 4 after the second, 7 after the
third and fourth — and the suggested channel escalates: phone, sms,
phone, email, then a registered letter for contact-required triggers
(letter, phone, sms, phone, registered letter otherwise). A
registered letter is refused before three attempts, and a channel
that bounced as `invalid_contact` must be traced and never retried
as-is. A delivered letter tells a ferritin or deferral donor, but
never a confirmed-positive or incidental-finding donor: those need a
conversation (`contacted` by phone or in person).

```bash
uv run veinline --db service.db --actor nurse-1 counselling attempt --id A-1 --notification N-1 --channel phone --outcome no_answer --at 2026-12-01T10:00 # exit 1
uv run veinline --db service.db --actor nurse-1 counselling attempt --id A-2 --notification N-1 --channel phone --outcome contacted --at 2026-12-03T10:00 # exit 1
```

Contacted is not complete: counselling is still owed.

## Partner tasks and counselling sessions

A confirmed positive may open lookback partner-notification tasks.
Partners are opaque references, never names; each task is due 14 days
after creation and resolves exactly once to `notified`, `declined`,
or `unreachable`.

```bash
uv run veinline --db service.db --actor nurse-1 counselling partner --id PT-1 --notification N-1 --partner-ref PARTNER-1 --created-on 2026-12-01 # exit 1
```

A session completes the counselling duty only when every required
topic for the trigger was covered, the donor confirmed understanding,
and a referral was made where the trigger requires one. Partial
sessions are recorded as partial, with the missing topics named.
Required topics for a confirmed positive are `result_meaning`,
`transmission_risk`, `partner_testing`, `treatment_referral`,
`future_donation`, and `confidentiality`; incidental findings need
`result_meaning`, `follow_up_testing`, `referral_options`, and
`future_donation`; ferritin needs `iron_deficiency`, `diet`,
`supplementation`, `donation_interval`, and `recheck`; deferrals need
`deferral_reason`, `duration`, `return_criteria`, and `health_advice`.

```bash
uv run veinline --db service.db --actor counsellor-1 counselling session --id S-1 --notification N-1 --topics result_meaning,transmission_risk,partner_testing,treatment_referral,future_donation,confidentiality --referral-to "sexual-health clinic" --understanding-confirmed --at 2026-12-04T11:00 # exit 1
uv run veinline --db service.db counselling overdue --on 2026-12-09 # exit 1
uv run veinline --db service.db --actor nurse-1 counselling partner-resolve PT-1 --outcome notified --resolved-on 2026-12-10
uv run veinline --db service.db counselling summary D-1 --on 2026-12-10
uv run veinline --db service.db counselling overdue --on 2026-12-10
```

The session was complete but the partner task was still pending, so
the notification was overdue on 2026-12-09, one day past its
2026-12-08 deadline. Resolving the task completes the duty.

## A ferritin letter

Ferritin and deferral donors may be told by a delivered letter, but
ferritin still requires counselling before the duty completes:

```bash
uv run veinline --db service.db --actor nurse-1 counselling notify --id N-2 --donor D-1 --trigger ferritin_deficient --ref FER-1 --triggered-on 2026-12-10 # exit 1
uv run veinline --db service.db --actor nurse-1 counselling attempt --id A-3 --notification N-2 --channel letter --outcome delivered_unconfirmed --at 2026-12-10T12:00 # exit 1
uv run veinline --db service.db --actor counsellor-1 counselling session --id S-2 --notification N-2 --topics iron_deficiency,diet,supplementation,donation_interval,recheck --understanding-confirmed --at 2026-12-11T11:00
uv run veinline --db service.db counselling summary D-1 --on 2026-12-11
```

## Rates

`counselling summary` (one donor) and `counselling overdue` (the
service, split by trigger) report exact-fraction rates: notification
and completion over all duties, counselling over notified donors
whose trigger requires it, and partner notification over tasks
actually opened. A rate with no denominator is `null`, never a
fabricated zero or one.
