# Billing: price lists, hospital contracts, and invoices

Money is integer minor units (pence/cents) everywhere — never a
float — so invoice arithmetic is exact. A price list carries a unit
price per component from an effective date, plus irradiated and
washed processing surcharges and an emergency delivery fee. A
contract binds one hospital to one price list with a whole-percent
discount, a whole-percent tax rate, and payment terms in days; it
starts `draft` or `active` and may later expire or be terminated.
Only one active contract may cover a hospital on any given day.

Generating an invoice for a hospital and period prices every unit
issued to that hospital in the period under its active contract:
the component price, a surcharge for each processing step actually
performed on the unit (irradiated, washed), and one emergency
delivery fee per emergency issue. A unit returned and accepted in
the period is credited back at its component price plus its
surcharges, shown as a credit note on the invoice. Lines are stored
per unit, so a unit can never be charged or credited twice on
non-cancelled invoices; cancelling an invoice frees its units for
rebilling. Discount then tax are applied to the net subtotal, each
rounded half up once in minor units; a credit-only invoice carries
no discount or tax. The contract terms are snapshotted onto the
invoice, so later contract changes never reprice it.

The walkthrough issues one red-cell unit on an emergency order and
returns it accepted the next day, so the December invoice is the
emergency fee alone: 18250 + 7500 − 18250 = 7500 subtotal, less 10%
discount, plus 20% tax, totalling 8100 minor units (81.00).

```bash
uv run veinline --db service.db init
uv run veinline --db service.db --actor nurse-1 donor add --id D-1 --name "Ada Example" --blood-group A+ --date-of-birth 1990-04-02 --sex female --weight-kg 68
uv run veinline --db service.db --actor nurse-1 donation collect --id DON-1 --donor D-1 --type whole_blood --volume-ml 450 --haemoglobin 140 --collected-at 2026-12-20T09:30
uv run veinline --db service.db --actor tech-1 component derive DON-1 --at 2026-12-20T11:00 --yield red_cells:280 --yield plasma:220
uv run veinline --db service.db --actor tech-1 test record DON-1 --code abo_rh_confirmation --stage initial --result negative --confirmed-group A+ --performed-at 2026-12-20T12:00
uv run veinline --db service.db --actor tech-1 test record DON-1 --code antibody_screen --stage initial --result negative --performed-at 2026-12-20T12:01
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_antigen_antibody --stage initial --result negative --performed-at 2026-12-20T12:02
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hiv_nat --stage initial --result negative --performed-at 2026-12-20T12:03
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_surface_antigen --stage initial --result negative --performed-at 2026-12-20T12:04
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hbv_nat --stage initial --result negative --performed-at 2026-12-20T12:05
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_antibody --stage initial --result negative --performed-at 2026-12-20T12:06
uv run veinline --db service.db --actor tech-1 test record DON-1 --code hcv_nat --stage initial --result negative --performed-at 2026-12-20T12:07
uv run veinline --db service.db --actor tech-1 test record DON-1 --code syphilis --stage initial --result negative --performed-at 2026-12-20T12:08
uv run veinline --db service.db --actor tech-1 test release DON-1
uv run veinline --db service.db --actor nurse-1 hospital add --id H-1 --name "North General" --contact lab@north
uv run veinline --db service.db --actor nurse-1 order place --id ORD-1 --hospital H-1 --urgency emergency --placed-at 2026-12-24T09:00 --required-by 2026-12-24T21:00 --placed-by lab-north --line red_cells:A+:PAT-77:1
uv run veinline --db service.db --actor tech-1 order allocate ORD-1 --at 2026-12-24T11:00
uv run veinline --db service.db --actor tech-1 order crossmatch AL-ORD-1-L1-1 --result compatible --performed-at 2026-12-24T11:30 --performed-by tech-1
uv run veinline --db service.db --actor tech-1 dispatch issue ORD-1 --id ISS-1 --at 2026-12-24T12:00
uv run veinline --db service.db --actor tech-1 dispatch return-record DON-1-RC1 --seal-intact --min-celsius 3 --max-celsius 5 --id RET-1 --at 2026-12-25T12:00
```

## Tariff, contract, and invoice generation

Prices are `component:minor-units` pairs, repeatable per component.
The contract below is active from 1 December, so it covers the
December period; generation without an active contract covering the
whole period is refused with exit `1`, as is generating the same
period twice.

```bash
uv run veinline --db service.db --actor finance-1 billing price-list-add --id PL-2026 --effective-from 2026-12-01 --price red_cells:18250 --price plasma:6400 --irradiated-surcharge-minor 1150 --washed-surcharge-minor 2300 --emergency-delivery-fee-minor 7500
uv run veinline --db service.db billing price-lists
uv run veinline --db service.db --actor finance-1 billing contract-add --id CON-1 --hospital H-1 --price-list PL-2026 --discount-percent 10 --tax-percent 20 --payment-terms-days 30 --starts-on 2026-12-01
uv run veinline --db service.db billing contracts --hospital H-1 --status active
uv run veinline --db service.db --actor finance-1 billing invoice-generate --hospital H-1 --period-start 2026-12-01 --period-end 2026-12-31 --id INV-1
uv run veinline --db service.db --actor finance-1 billing invoice-generate --hospital H-1 --period-start 2026-12-01 --period-end 2026-12-31 --id INV-2 # exit 1
uv run veinline --db service.db billing invoices --hospital H-1 --status draft
```

## Issue, overdue chase, payment, statement

Issuing stamps the issue date and derives the due date from the
payment terms (30 days here, so 5 January issue is due 4 February).
`billing overdue` prints every open invoice past due and exits `1`
while any exist, so a scheduled check can alert on the exit code.
Paying settles the balance on the hospital statement, which reports
balance, overdue, paid, draft, and credited amounts in minor units
in JSON and as major.minor in text. A draft or issued invoice may
be cancelled instead; paid and cancelled are terminal, and an
overdue invoice must be paid rather than quietly voided.

```bash
uv run veinline --db service.db --actor finance-1 billing invoice-issue INV-1 --on 2027-01-05
uv run veinline --db service.db billing overdue --on 2027-02-04
uv run veinline --db service.db billing overdue --hospital H-1 --on 2027-02-05 # exit 1
uv run veinline --db service.db billing statement H-1 --on 2027-02-05
uv run veinline --db service.db --actor finance-1 billing invoice-pay INV-1 --on 2027-02-10
uv run veinline --db service.db billing overdue --on 2027-02-11
uv run veinline --db service.db billing statement H-1 --on 2027-02-11
```

Every mutation requires `--actor` and writes its audit row in the
same transaction as the change. Refusals that conflict with current
state — no active contract, a unit already invoiced or credited,
nothing to bill, a forbidden status move — exit `1`; unusable input
such as a price that is not integer minor units, an unknown
component or status, or a malformed date exits `2`.
