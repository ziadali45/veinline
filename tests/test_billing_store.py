"""Billing persistence: price lists and contracts."""

from __future__ import annotations

from datetime import date

import pytest

from billing_helpers import (
    PERIOD_END,
    PERIOD_START,
    issue_and_return,
    issue_emergency_units,
    make_contract,
    make_price_list,
    tariff_and_contract,
)
from conftest import ACTOR, refused
from order_helpers import issued_order, make_hospital
from veinline.billing import (
    ContractStatus,
    InvoiceStatus,
    PriceList,
    PriceListItem,
)
from veinline.billing_store import BillingStore
from veinline.blood import ComponentType
from veinline.store import Store


@pytest.fixture(name="billing")
def billing_fixture(store: Store) -> BillingStore:
    return BillingStore(store)


@pytest.fixture(name="hospital")
def hospital_fixture(store: Store) -> str:
    return make_hospital(store).hospital_id


def test_price_list_round_trip_and_listing(billing: BillingStore, store: Store) -> None:
    created = make_price_list(store)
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


def test_contract_lifecycle_and_overlap_guard(
        billing: BillingStore, hospital: str, store: Store) -> None:
    make_price_list(store)
    draft = make_contract(store, status=ContractStatus.DRAFT)
    assert draft.status is ContractStatus.DRAFT
    refused("no_active_contract",
            lambda: billing.active_contract_for(hospital, PERIOD_START, PERIOD_END))
    active = billing.transition_contract("CON-1", ContractStatus.ACTIVE, actor=ACTOR)
    assert active.status is ContractStatus.ACTIVE
    assert billing.active_contract_for(hospital, PERIOD_START, PERIOD_END).contract_id == "CON-1"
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


def test_contract_references_and_start_status(billing: BillingStore, store: Store) -> None:
    make_price_list(store)
    refused("hospital_not_found", lambda: make_contract(store))
    make_hospital(store)
    refused("price_list_not_found", lambda: make_contract(store, price_list_id="PL-404"))
    refused("contract_must_start_draft_or_active",
            lambda: make_contract(store, status=ContractStatus.TERMINATED))
    make_contract(store)
    refused("duplicate_contract", lambda: make_contract(store, "CON-1"))
    refused("contract_not_found", lambda: billing.get_contract("CON-404"))
    refused("blank_actor", lambda: make_contract(store, "CON-9", actor="",
                                                starts_on=date(2027, 6, 1)))



def billed_store(store: Store) -> BillingStore:
    """H-1 with tariff+contract, emergency issue, U-2 returned accepted."""
    issue_and_return(store)
    tariff_and_contract(store)
    return BillingStore(store)


@pytest.fixture(name="billed_billing")
def billed_fixture(store: Store) -> BillingStore:
    return billed_store(store)


@pytest.fixture(name="invoiced_billing")
def invoiced_fixture(billed_billing: BillingStore) -> BillingStore:
    billed_billing.generate_invoice("H-1", PERIOD_START, PERIOD_END,
                                    invoice_id="INV-1", actor=ACTOR)
    return billed_billing


def test_generate_invoice_exact_totals_and_credit_note(
        billed_billing: BillingStore, store: Store) -> None:
    billing = billed_billing
    detail = billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR,
                                      invoice_id="INV-1")
    generated = detail.invoice
    assert generated.status is InvoiceStatus.DRAFT
    # 2x18250 + 1150 irradiated + 2300 washed + 7500 emergency
    # - 18250 credit = 29200; -10% = 26280; +20% tax = 31536.
    assert (generated.totals.subtotal_minor, generated.totals.discount_minor) == (29_200, 2_920)
    assert (generated.totals.tax_minor, generated.total_minor) == (5_256, 31_536)
    kinds = [(line.kind.value, line.unit_id, line.amount_minor) for line in detail.lines]
    assert kinds == [("component", "U-1", 18_250), ("irradiated", "U-1", 1_150),
                     ("washed", "U-1", 2_300), ("component", "U-2", 18_250),
                     ("emergency_delivery", None, 7_500), ("credit", "U-2", -18_250)]
    note = detail.credit_note
    assert note is not None and (note.credit_note_id, note.credited_minor) == ("INV-1-CN", 18_250)
    assert billing.get_invoice("INV-1") == detail
    assert [item.invoice_id for item in billing.list_invoices(hospital_id="H-1")] == ["INV-1"]
    trail = store.audit_trail("invoice", "INV-1")
    assert [row["action"] for row in trail] == ["invoice.generate"]


def test_generate_refuses_double_invoice_and_double_credit(invoiced_billing: BillingStore) -> None:
    refused("double_invoice", lambda: invoiced_billing.generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-2"))
    # A period holding only the return day still hits the credit guard
    # once the charge day is excluded.
    refused("double_credit", lambda: invoiced_billing.generate_invoice(
        "H-1", date(2026, 12, 25), PERIOD_END, actor=ACTOR, invoice_id="INV-3"))


def test_generate_refusals(billing: BillingStore, hospital: str, store: Store) -> None:
    def generate(hospital_id: str = hospital, start: date = PERIOD_START,
                 end: date = PERIOD_END, actor: str = ACTOR) -> object:
        return billing.generate_invoice(hospital_id, start, end, actor=actor)

    refused("no_active_contract", generate)
    tariff_and_contract(store)
    refused("nothing_to_invoice", generate)
    refused("invoice_period_inverted", lambda: generate(start=PERIOD_END, end=PERIOD_START))
    refused("hospital_not_found", lambda: generate("H-404"))
    refused("blank_actor", lambda: generate(actor=" "))
    refused("invoice_not_found", lambda: billing.get_invoice("INV-404"))


def test_generate_default_id_and_unpriced_component(store: Store) -> None:
    issue_emergency_units(store, quantity=1)
    tariff = PriceList("PL-2026", date(2026, 12, 1),
                       (PriceListItem(ComponentType.PLASMA, 6_400),))
    BillingStore(store).create_price_list(tariff, actor=ACTOR)
    make_contract(store)
    refused("component_not_priced", lambda: BillingStore(store).generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=ACTOR))


def test_invoice_lifecycle_issue_overdue_pay(invoiced_billing: BillingStore, store: Store) -> None:
    refused("invoice_transition_forbidden", lambda: invoiced_billing.transition_invoice(
        "INV-1", InvoiceStatus.PAID, actor=ACTOR, on=date(2027, 1, 5)))
    issued = invoiced_billing.transition_invoice("INV-1", InvoiceStatus.ISSUED, actor=ACTOR,
                                        on=date(2027, 1, 5)).invoice
    assert issued.issued_on == date(2027, 1, 5)
    assert issued.due_date == date(2027, 2, 4)  # 30-day terms
    assert invoiced_billing.overdue_invoices(date(2027, 2, 4)) == ()
    overdue_ids = [item.invoice_id for item in invoiced_billing.overdue_invoices(date(2027, 2, 5))]
    assert overdue_ids == ["INV-1"]
    refused("invoice_not_overdue_yet", lambda: invoiced_billing.transition_invoice(
        "INV-1", InvoiceStatus.OVERDUE, actor=ACTOR, on=date(2027, 2, 4)))
    refused("payment_before_issue", lambda: invoiced_billing.transition_invoice(
        "INV-1", InvoiceStatus.PAID, actor=ACTOR, on=date(2027, 1, 1)))
    overdue = invoiced_billing.transition_invoice("INV-1", InvoiceStatus.OVERDUE, actor=ACTOR,
                                         on=date(2027, 2, 5)).invoice
    assert overdue.status is InvoiceStatus.OVERDUE
    refused("invoice_transition_forbidden", lambda: invoiced_billing.transition_invoice(
        "INV-1", InvoiceStatus.CANCELLED, actor=ACTOR, on=date(2027, 2, 6)))
    paid = invoiced_billing.transition_invoice("INV-1", InvoiceStatus.PAID, actor=ACTOR,
                                      on=date(2027, 2, 10)).invoice
    assert paid.paid_on == date(2027, 2, 10)
    assert invoiced_billing.overdue_invoices(date(2027, 3, 1)) == ()
    invoice_trail = store.audit_trail("invoice", "INV-1")
    assert [row["action"] for row in invoice_trail] == ["invoice.generate", "invoice.issued",
                                                "invoice.overdue", "invoice.paid"]


def test_cancelled_invoice_frees_units_for_rebilling(invoiced_billing: BillingStore) -> None:
    invoiced_billing.transition_invoice("INV-1", InvoiceStatus.CANCELLED, actor=ACTOR,
                               on=date(2027, 1, 5))
    rebilled = invoiced_billing.generate_invoice("H-1", PERIOD_START, PERIOD_END, actor=ACTOR,
                                        invoice_id="INV-2")
    assert rebilled.invoice.total_minor == 31_536


def test_statement_balances_in_minor_units(invoiced_billing: BillingStore) -> None:
    draft = invoiced_billing.statement("H-1", as_of=date(2027, 1, 5))
    assert (draft.balance_minor, draft.draft_minor, draft.credits_minor) == (0, 31_536, 18_250)
    invoiced_billing.transition_invoice("INV-1", InvoiceStatus.ISSUED, actor=ACTOR,
                                        on=date(2027, 1, 5))
    open_statement = invoiced_billing.statement("H-1", as_of=date(2027, 2, 10))
    assert open_statement.balance_minor == 31_536
    assert open_statement.overdue_minor == 31_536
    assert open_statement.paid_minor == 0
    invoiced_billing.transition_invoice("INV-1", InvoiceStatus.PAID, actor=ACTOR,
                                        on=date(2027, 2, 10))
    settled = invoiced_billing.statement("H-1", as_of=date(2027, 2, 11))
    assert (settled.balance_minor, settled.overdue_minor, settled.paid_minor) == (0, 0, 31_536)
    assert [item.invoice_id for item in settled.invoices] == ["INV-1"]
    refused("hospital_not_found", lambda: invoiced_billing.statement("H-404"))


def test_adjacent_active_contracts_coexist_without_overlap(
        hospital: str, store: Store, billing: BillingStore) -> None:
    tariff_2026 = make_price_list(store)
    assert tariff_2026.price_list_id == "PL-2026"
    make_contract(store, ends_on=date(2026, 12, 31))
    successor = make_contract(store, "CON-2027", starts_on=date(2027, 1, 1))
    assert successor.status is ContractStatus.ACTIVE and successor.ends_on is None
    january = billing.active_contract_for(hospital, date(2027, 1, 1), date(2027, 1, 31))
    assert january.contract_id == "CON-2027"
    # An active contract exists, but none covers the November period.
    refused("no_active_contract", lambda: billing.active_contract_for(
        hospital, date(2026, 11, 1), date(2026, 11, 30)))


def test_invoice_refused_before_price_list_takes_effect(
        store: Store, hospital: str, billing: BillingStore) -> None:
    late_tariff = PriceList("PL-LATE", date(2026, 12, 15),
                            (PriceListItem(ComponentType.RED_CELLS, 18_250),))
    billing.create_price_list(late_tariff, actor=ACTOR)
    make_contract(store, price_list_id="PL-LATE")
    refused("price_list_not_effective", lambda: billing.generate_invoice(
        hospital, PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-LATE"))


def test_urgent_issue_invoice_has_no_emergency_fee(store: Store) -> None:
    urgent_issue_id = issued_order(store, quantity=1)
    assert urgent_issue_id == "ISS-1"
    urgent_contract = tariff_and_contract(store)
    assert urgent_contract.contract_id == "CON-1"
    urgent_detail = BillingStore(store).generate_invoice(
        "H-1", PERIOD_START, PERIOD_END, actor=ACTOR, invoice_id="INV-URGENT")
    assert [(line.kind.value, line.amount_minor) for line in urgent_detail.lines] == [
        ("component", 18_250)]
    # 18250 - 10% discount + 20% tax on the discounted amount.
    assert urgent_detail.invoice.total_minor == 19_710
    assert urgent_detail.credit_note is None


def test_overdue_invoices_can_be_scoped_to_one_hospital(
        invoiced_billing: BillingStore) -> None:
    issued_for_scope = invoiced_billing.transition_invoice(
        "INV-1", InvoiceStatus.ISSUED, actor=ACTOR, on=date(2027, 1, 5))
    assert issued_for_scope.invoice.due_date == date(2027, 2, 4)
    scoped = invoiced_billing.overdue_invoices(date(2027, 2, 5), hospital_id="H-1")
    assert [invoice.invoice_id for invoice in scoped] == ["INV-1"]
    assert invoiced_billing.overdue_invoices(date(2027, 2, 5), hospital_id="H-OTHER") == ()
