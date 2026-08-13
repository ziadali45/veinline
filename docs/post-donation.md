# Post-donation information

`post-donation` is the donor-initiated side of safety: a donor who
develops symptoms, starts a medicine, remembers a risk, travels, is
vaccinated, or tests positive elsewhere after donating tells the
service, and the service acts on the components from that donation.
Recipient lookback and adverse-reaction haemovigilance live in their
own areas; this area records the intake, quarantines what it still
holds, and hands hospital recall notices and recipient-lookback
referrals to the areas that own them.

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group O- --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor nurse-1 post-donation report PDI-1 --donor D-1 --donation DON-1 --donated-on 2026-12-20 --onset 2026-12-23 --category illness --details "fever since Tuesday" --channel phone --at 2026-12-24T09:00 # exit 1
uv run veinline --db service.db --actor nurse-1 post-donation triage PDI-1 --at 2026-12-24T10:00
uv run veinline --db service.db --actor nurse-1 post-donation action PDI-1 --at 2026-12-24T11:00
uv run veinline --db service.db post-donation letter PDI-1
uv run veinline --db service.db --actor nurse-1 post-donation notify N-1 --report PDI-1 --channel letter --dispatched-on 2026-12-24 --at 2026-12-24T12:00
uv run veinline --db service.db --actor nurse-1 post-donation close PDI-1 --at 2026-12-24T13:00
uv run veinline --db service.db post-donation standing PDI-1 --at 2026-12-24T14:00
uv run veinline --db service.db post-donation summary --at 2026-12-24T14:00
```

## Risk windows and dispositions

Each category carries a risk window — the last day after donation
whose onset still implicates the components. Onset on or before the
donation always implicates them, because the condition was present
but undisclosed.

| Category | Window (days) | Deferral recommendation |
| --- | ---: | --- |
| `illness` | 14 | temporary, 14 days from onset |
| `medication_started` | 7 | temporary, 28 days from onset |
| `risk_behaviour` | 90 | temporary, 90 days from onset |
| `travel` | 28 | temporary, 28 days from onset |
| `vaccination` | 28 | temporary, 28 days from onset |
| `positive_test_elsewhere` | 90 | permanent, pending confirmatory testing |
| `other` | 14 | temporary 14 days inside the window, none outside |

The deferral is a recommendation to the eligibility area, never an
override of it. Inside the window, each component from the donation
gets exactly one disposition by its current state: in stock is
quarantined (a reservation is released), issued raises a hospital
recall notice, transfused raises a recipient-lookback referral, and
expired or discarded is recorded as no action. Outside the window
every component is no action. `action` stores every disposition and
moves in-stock units to quarantine in the same transaction; it
exits `1` while a hospital notice or lookback referral is owed.
`report` exits `1` while any component needs action.

Intake verifies the donation belongs to the reporting donor and was
collected on the claimed date, so a mistyped identifier cannot
quarantine another donor's components. The audit trail records the
category and counts, never the donor's reported details.

## Lifecycle and SLA

A case moves `received` → `triaged` → `actioned` → `closed`, one
stage at a time, with honest stage timestamps. Triage is due within
one working day (Monday to Friday) of the report. When a component
was already transfused, the hospital notice is due the same
calendar day the donor reported — a weekend does not wait. A stage
completed late breaches forever; a pending stage breaches once its
deadline passes. `standing` exits `1` while a case is open or
breached, `summary` exits `1` while any open case breaches, and
`overdue` lists the breaching cases.

## Donor letters

The outcome selects exactly one letter template: a positive test
elsewhere gets a test-result referral, a deferral recommendation
gets a deferral letter naming the wait-until date, and no deferral
gets a thank-you/no-action letter. The letter speaks only about the
donor — their donation date, what they reported in general words,
and what it means for their next donation. It never names a
hospital, a component, or another patient, and never quotes the
report details back. `notify` records the dispatch channel and date
once the case is actioned, and refuses a template that does not
match the outcome.
