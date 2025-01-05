"""Billing persistence: price lists and contracts."""

from __future__ import annotations

from datetime import date

from billing_helpers import (
    PERIOD_END,
    PERIOD_START,
    issue_emergency_units,
    make_contract,
    make_price_list,
    return_unit,
)
from conftest import ACTOR, refused
from order_helpers import make_hospital
from veinline.billing import (
    Contract,
    ContractStatus,
    InvoiceLineKind,
    InvoiceStatus,
    PriceList,
    PriceListItem,
    summarise_lines,
)
from veinline.billing_store import BillingStore
from veinline.blood import ComponentType
from veinline.store import Store


def test_price_list_round_trip_and_listing(store: Store) -> None:
    created = make_price_list(store)
    billing = BillingStore(store)
    assert billing.get_price_list("PL-2026") == created
    assert created.price_for(ComponentType.RED_CELLS) == 18_250
    assert [item.price_list_id for item in billing.list_price_lists()] == ["PL-2026"]
    trail = store.audit_trail("price_list", "PL-2026")
    assert [row["action"] for row in trail] == ["price_list.create"]
    refused("duplicate_price_list", lambda: make_price_list(store))
    refused("price_list_not_found", lambda: billing.get_price_list("PL-404"))
    refused("bad_page", lambda: billing.list_price_lists(limit=0))


def test_price_list_blank_actor_refused(store: Store) -> None:
    tariff = PriceList("PL-1", date(2026, 12, 1),
                       (PriceListItem(ComponentType.PLASMA, 6_400),))
    refused("blank_actor",
            lambda: BillingStore(store).create_price_list(tariff, actor=" "))


def test_contract_lifecycle_and_overlap_guard(store: Store) -> None:
    make_hospital(store)
    make_price_list(store)
    billing = BillingStore(store)
    draft = make_contract(store, status=ContractStatus.DRAFT)
    assert draft.status is ContractStatus.DRAFT
    refused("no_active_contract",
            lambda: billing.active_contract_for("H-1", PERIOD_START, PERIOD_END))
    active = billing.transition_contract("CON-1", ContractStatus.ACTIVE, actor=ACTOR)
    assert active.status is ContractStatus.ACTIVE
    assert billing.active_contract_for("H-1", PERIOD_START, PERIOD_END).contract_id == "CON-1"
    refused("active_contract_exists", lambda: make_contract(store, "CON-2"))
    refused("contract_transition_forbidden",
            lambda: billing.transition_contract("CON-1", ContractStatus.DRAFT, actor=ACTOR))
    billing.transition_contract("CON-1", ContractStatus.EXPIRED, actor=ACTOR)
    successor = make_contract(store, "CON-2", starts_on=date(2027, 1, 1))
    assert successor.status is ContractStatus.ACTIVE
    listed = billing.list_contracts(hospital_id="H-1", status=ContractStatus.ACTIVE)
    assert [contract.contract_id for contract in listed] == ["CON-2"]
    trail = store.audit_trail("contract", "CON-1")
    assert [row["action"] for row in trail] == ["contract.create", "contract.active",
                                                "contract.expired"]


def test_contract_references_and_start_status(store: Store) -> None:
    billing = BillingStore(store)
    make_price_list(store)
    refused("hospital_not_found", lambda: make_contract(store))
    make_hospital(store)
    refused("price_list_not_found", lambda: make_contract(store, price_list_id="PL-404"))
    refused("contract_must_start_draft_or_active",
            lambda: make_contract(store, status=ContractStatus.TERMINATED))
    make_contract(store)
    refused("duplicate_contract", lambda: make_contract(store))
    refused("contract_not_found", lambda: billing.get_contract("CON-404"))
    orphan = Contract("CON-9", "H-1", "PL-2026", 0, 0, 14, date(2027, 6, 1),
                      status=ContractStatus.ACTIVE)
    refused("blank_actor", lambda: billing.create_contract(orphan, actor=""))



def billed_store(store: Store) -> BillingStore:
    """H-1 with tariff+contract, emergency issue, U-2 returned accepted."""
    issue_emergency_units(store)
    return_unit(store)
    make_price_list(store)
    make_contract(store)
    return BillingStore(store)


def test_generate_invoice_exact_totals_and_credit_note(store: Store) -> None:
    billing = billed_store(store)
    detail = billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR,
                                      invoice_id="INV-1")
    invoice = detail.invoice
    assert invoice.status is InvoiceStatus.DRAFT
    # 2x18250 + 1150 irradiated + 2300 washed + 7500 emergency
    # - 18250 credit = 29200; -10% = 26280; +20% tax = 31536.
    assert (invoice.subtotal_minor, invoice.discount_minor) == (29_200, 2_920)
    assert (invoice.tax_minor, invoice.total_minor) == (5_256, 31_536)
    kinds = [(line.kind, line.unit_id, line.amount_minor) for line in detail.lines]
    assert kinds == [(InvoiceLineKind.COMPONENT, "U-1", 18_250),
                     (InvoiceLineKind.IRRADIATED, "U-1", 1_150),
                     (InvoiceLineKind.WASHED, "U-1", 2_300),
                     (InvoiceLineKind.COMPONENT, "U-2", 18_250),
                     (InvoiceLineKind.EMERGENCY_DELIVERY, None, 7_500),
                     (InvoiceLineKind.CREDIT, "U-2", -18_250)]
    summary = {(item.kind, item.quantity, item.amount_minor)
               for item in summarise_lines(detail.lines)}
    assert (InvoiceLineKind.COMPONENT, 2, 36_500) in summary
    note = detail.credit_note
    assert note is not None and (note.credit_note_id, note.total_minor) == ("INV-1-CN", 18_250)
    assert billing.get_invoice("INV-1") == detail
    assert [item.invoice_id for item in billing.list_invoices(hospital_id="H-1")] == ["INV-1"]
    trail = store.audit_trail("invoice", "INV-1")
    assert [row["action"] for row in trail] == ["invoice.generate"]


def test_generate_refuses_double_invoice_and_double_credit(store: Store) -> None:
    billing = billed_store(store)
    billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-1")
    refused("double_invoice", lambda: billing.generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-2"))
    # A period holding only the return day still hits the credit guard
    # once the charge day is excluded.
    refused("double_credit", lambda: billing.generate_invoice(
        "H-1", date(2026, 12, 25), PERIOD_END, actor=ACTOR, invoice_id="INV-3"))


def test_generate_refusals(store: Store) -> None:
    billing = BillingStore(store)
    make_hospital(store)
    refused("no_active_contract", lambda: billing.generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=ACTOR))
    make_price_list(store)
    make_contract(store)
    refused("nothing_to_invoice", lambda: billing.generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=ACTOR))
    refused("invoice_period_inverted", lambda: billing.generate_invoice(
        "H-1", PERIOD_END, PERIOD_START, actor=ACTOR))
    refused("hospital_not_found", lambda: billing.generate_invoice(
        "H-404", PERIOD_START, PERIOD_END, actor=ACTOR))
    refused("blank_actor", lambda: billing.generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=" "))
    refused("invoice_not_found", lambda: billing.get_invoice("INV-404"))


def test_generate_default_id_and_unpriced_component(store: Store) -> None:
    issue_emergency_units(store, quantity=1)
    tariff = PriceList("PL-2026", date(2026, 12, 1),
                       (PriceListItem(ComponentType.PLASMA, 6_400),))
    BillingStore(store).create_price_list(tariff, actor=ACTOR)
    make_contract(store)
    refused("component_not_priced", lambda: BillingStore(store).generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=ACTOR))


def test_invoice_lifecycle_issue_overdue_pay(store: Store) -> None:
    billing = billed_store(store)
    billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-1")
    refused("invoice_transition_forbidden", lambda: billing.transition_invoice(
        "INV-1", InvoiceStatus.PAID, actor=ACTOR, on=date(2027, 1, 5)))
    issued = billing.transition_invoice("INV-1", InvoiceStatus.ISSUED, actor=ACTOR,
                                        on=date(2027, 1, 5)).invoice
    assert issued.issued_on == date(2027, 1, 5)
    assert issued.due_date == date(2027, 2, 4)  # 30-day terms
    assert billing.overdue_invoices(date(2027, 2, 4)) == ()
    assert [item.invoice_id for item in billing.overdue_invoices(date(2027, 2, 5))] == ["INV-1"]
    refused("invoice_not_overdue_yet", lambda: billing.transition_invoice(
        "INV-1", InvoiceStatus.OVERDUE, actor=ACTOR, on=date(2027, 2, 4)))
    refused("payment_before_issue", lambda: billing.transition_invoice(
        "INV-1", InvoiceStatus.PAID, actor=ACTOR, on=date(2027, 1, 1)))
    overdue = billing.transition_invoice("INV-1", InvoiceStatus.OVERDUE, actor=ACTOR,
                                         on=date(2027, 2, 5)).invoice
    assert overdue.status is InvoiceStatus.OVERDUE
    refused("invoice_transition_forbidden", lambda: billing.transition_invoice(
        "INV-1", InvoiceStatus.CANCELLED, actor=ACTOR, on=date(2027, 2, 6)))
    paid = billing.transition_invoice("INV-1", InvoiceStatus.PAID, actor=ACTOR,
                                      on=date(2027, 2, 10)).invoice
    assert paid.paid_on == date(2027, 2, 10)
    assert billing.overdue_invoices(date(2027, 3, 1)) == ()
    trail = store.audit_trail("invoice", "INV-1")
    assert [row["action"] for row in trail] == ["invoice.generate", "invoice.issued",
                                                "invoice.overdue", "invoice.paid"]


def test_cancelled_invoice_frees_units_for_rebilling(store: Store) -> None:
    billing = billed_store(store)
    billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-1")
    billing.transition_invoice("INV-1", InvoiceStatus.CANCELLED, actor=ACTOR,
                               on=date(2027, 1, 5))
    rebilled = billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR,
                                        invoice_id="INV-2")
    assert rebilled.invoice.total_minor == 31_536


def test_statement_balances_in_minor_units(store: Store) -> None:
    billing = billed_store(store)
    billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-1")
    draft = billing.statement("H-1", as_of=date(2027, 1, 5))
    assert (draft.balance_minor, draft.draft_minor, draft.credited_minor) == (0, 31_536, 18_250)
    billing.transition_invoice("INV-1", InvoiceStatus.ISSUED, actor=ACTOR, on=date(2027, 1, 5))
    open_statement = billing.statement("H-1", as_of=date(2027, 2, 10))
    assert open_statement.balance_minor == 31_536
    assert open_statement.overdue_minor == 31_536
    assert open_statement.paid_minor == 0
    billing.transition_invoice("INV-1", InvoiceStatus.PAID, actor=ACTOR, on=date(2027, 2, 10))
    settled = billing.statement("H-1", as_of=date(2027, 2, 11))
    assert (settled.balance_minor, settled.overdue_minor, settled.paid_minor) == (0, 0, 31_536)
    assert [item.invoice_id for item in settled.invoices] == ["INV-1"]
    refused("hospital_not_found", lambda: billing.statement("H-404"))
