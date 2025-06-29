"""Billing domain: minor-unit money, price lists, contracts."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from billing_helpers import domain_tariff
from conftest import refused
from veinline.billing import (
    BillingTerms,
    Contract,
    ContractStatus,
    Invoice,
    InvoiceLine,
    InvoiceLineKind,
    InvoiceStatus,
    PriceList,
    compute_totals,
    contract_transition_refusal,
    credit_note_for,
    format_money,
    invoice_transition_refusal,
    percent_of,
    summarise_lines,
    validate_contract,
    validate_invoice,
    validate_invoice_line,
    validate_price_list,
)
from veinline.blood import ComponentType

_TARIFF = domain_tariff()
_TERMS = BillingTerms(10, 20, 30)
_CONTRACT = Contract("CON-1", "H-1", "PL-2027", _TERMS, date(2027, 1, 1))


def price_list(**overrides: object) -> PriceList:
    return replace(_TARIFF, **overrides)  # type: ignore[arg-type]


def contract(**overrides: object) -> Contract:
    return replace(_CONTRACT, **overrides)  # type: ignore[arg-type]


def test_percent_of_rounds_half_up_in_minor_units() -> None:
    assert percent_of(10_005, 10) == 1_001  # 1000.5 rounds up
    assert percent_of(10_004, 10) == 1_000
    assert percent_of(-10_005, 10) == -1_001
    assert percent_of(0, 20) == 0


def test_format_money() -> None:
    assert format_money(18_250) == "182.50"
    assert format_money(5) == "0.05"
    assert format_money(-1_205) == "-12.05"
    assert format_money(0) == "0.00"


def test_price_list_validation_and_lookup() -> None:
    checked = validate_price_list(price_list(price_list_id=" PL-2027 "))
    assert checked.price_list_id == "PL-2027"
    assert checked.price_for(ComponentType.PLASMA) == 6_400
    refused("component_not_priced", lambda: checked.price_for(ComponentType.PLATELETS))
    refused("price_list_without_items", lambda: validate_price_list(price_list(items=())))
    plasma = checked.items[1]
    duplicate = (plasma, replace(plasma, unit_price_minor=2))
    refused("duplicate_price_item", lambda: validate_price_list(price_list(items=duplicate)))
    refused("unit_price_minor_out_of_range",
            lambda: validate_price_list(price_list(
                items=(replace(plasma, unit_price_minor=-1),))))
    refused("invalid_irradiated_surcharge_minor",
            lambda: validate_price_list(price_list(irradiated_surcharge_minor=11.5)))
    refused("invalid_washed_surcharge_minor",
            lambda: validate_price_list(price_list(washed_surcharge_minor=True)))


def test_contract_validation_terms_and_coverage() -> None:
    checked = validate_contract(contract(ends_on=date(2027, 12, 31)))
    assert checked.status is ContractStatus.DRAFT
    assert checked.terms.due_date(date(2027, 2, 1)) == date(2027, 3, 3)
    assert checked.covers(date(2027, 1, 1), date(2027, 1, 31))
    assert not checked.covers(date(2026, 12, 1), date(2026, 12, 31))
    assert not checked.covers(date(2027, 12, 1), date(2028, 1, 31))
    assert validate_contract(contract()).covers(date(2030, 1, 1), date(2030, 1, 31))
    refused("contract_end_before_start",
            lambda: validate_contract(contract(ends_on=date(2026, 12, 31))))
    refused("discount_percent_out_of_range",
            lambda: validate_contract(contract(terms=BillingTerms(91, 20, 30))))
    refused("tax_percent_out_of_range",
            lambda: validate_contract(contract(terms=BillingTerms(10, -1, 30))))
    refused("payment_terms_days_out_of_range",
            lambda: validate_contract(contract(terms=BillingTerms(10, 20, 181))))


@pytest.mark.parametrize(("current", "target", "expected"), [
    (ContractStatus.DRAFT, ContractStatus.ACTIVE, None),
    (ContractStatus.ACTIVE, ContractStatus.EXPIRED, None),
    (ContractStatus.EXPIRED, ContractStatus.TERMINATED, None),
    (ContractStatus.DRAFT, ContractStatus.EXPIRED, "contract_transition_forbidden"),
    (ContractStatus.TERMINATED, ContractStatus.ACTIVE, "contract_transition_forbidden"),
    (ContractStatus.ACTIVE, ContractStatus.ACTIVE, "contract_status_unchanged")])
def test_contract_transition_guards(
        current: ContractStatus, target: ContractStatus, expected: str | None) -> None:
    assert contract_transition_refusal(current, target) == expected


def line(kind: InvoiceLineKind, quantity: int, price: int, **refs: object) -> InvoiceLine:
    fields: dict[str, object] = {
        "line_id": f"INV-1-{kind.value}-{refs.get('unit_id', 'x')}", "invoice_id": "INV-1",
        "kind": kind, "description": kind.value, "quantity": quantity,
        "unit_price_minor": price, "amount_minor": quantity * price}
    fields.setdefault("issue_id", "ISS-1")
    fields.update(refs)
    return InvoiceLine(**fields)  # type: ignore[arg-type]


def sample_lines() -> tuple[InvoiceLine, ...]:
    red = ComponentType.RED_CELLS
    return (line(InvoiceLineKind.COMPONENT, 1, 18_250, component_type=red, unit_id="U-1"),
            line(InvoiceLineKind.COMPONENT, 1, 18_250, component_type=red, unit_id="U-2"),
            line(InvoiceLineKind.IRRADIATED, 1, 1_150, component_type=red, unit_id="U-1"),
            line(InvoiceLineKind.EMERGENCY_DELIVERY, 1, 7_500),
            line(InvoiceLineKind.CREDIT, -1, 18_250, component_type=red, unit_id="U-2"))


def test_invoice_totals_exact_minor_units() -> None:
    totals = make_invoice().totals
    # subtotal 18250*2 + 1150 + 7500 - 18250 = 26900; discount 2690;
    # taxable 24210; tax 4842; total 29052.
    assert (totals.subtotal_minor, totals.discount_minor) == (26_900, 2_690)
    assert (totals.tax_minor, totals.total_minor) == (4_842, 29_052)


def test_credit_only_invoice_has_no_discount_or_tax() -> None:
    credits = (line(InvoiceLineKind.CREDIT, -1, 6_400,
                    component_type=ComponentType.PLASMA, unit_id="U-9"),)
    totals = compute_totals(credits, _TERMS)
    assert (totals.subtotal_minor, totals.discount_minor, totals.tax_minor) == (-6_400, 0, 0)
    assert totals.total_minor == -6_400


def test_line_validation_guards() -> None:
    assert validate_invoice_line(sample_lines()[0]).amount_minor == 18_250
    refused("zero_invoice_quantity",
            lambda: validate_invoice_line(line(InvoiceLineKind.COMPONENT, 0, 100)))
    refused("credit_quantity_positive",
            lambda: validate_invoice_line(line(InvoiceLineKind.CREDIT, 1, 100)))
    refused("charge_quantity_negative",
            lambda: validate_invoice_line(line(InvoiceLineKind.WASHED, -1, 100)))
    bad = InvoiceLine("L-1", "INV-1", InvoiceLineKind.COMPONENT, "x", 2, 100, 201)
    refused("invoice_line_amount_mismatch", lambda: validate_invoice_line(bad))


def test_summarise_lines_aggregates_per_component_and_surcharge() -> None:
    summary = summarise_lines(sample_lines())
    rendered = [(item.line_kind.value, item.component_type.value if item.component_type else None,
                 item.total_quantity, item.total_amount_minor) for item in summary]
    assert rendered == [("component", "red_cells", 2, 36_500),
                        ("irradiated", "red_cells", 1, 1_150),
                        ("emergency_delivery", None, 1, 7_500),
                        ("credit", "red_cells", -1, -18_250)]


def make_invoice(**overrides: object) -> Invoice:
    totals = compute_totals(sample_lines(), _TERMS)
    base = Invoice("INV-1", "H-1", "CON-1", date(2027, 1, 1), date(2027, 1, 31),
                   _TERMS, totals)
    return replace(base, **overrides)  # type: ignore[arg-type]


def test_validate_invoice_and_credit_note() -> None:
    invoice = validate_invoice(make_invoice(), sample_lines())
    note = credit_note_for(invoice, sample_lines())
    assert note is not None
    assert (note.credit_note_id, note.credited_minor,
            len(note.credit_lines)) == ("INV-1-CN", 18_250, 1)
    assert credit_note_for(invoice, sample_lines()[:1]) is None
    wrong_totals = replace(invoice.totals, total_minor=1)
    refused("invoice_totals_mismatch",
            lambda: validate_invoice(make_invoice(totals=wrong_totals), sample_lines()))
    refused("invoice_period_inverted",
            lambda: validate_invoice(make_invoice(period_end=date(2026, 12, 31)),
                                     sample_lines()))
    refused("invoice_without_lines", lambda: validate_invoice(make_invoice(), ()))


@pytest.mark.parametrize(("current", "target", "expected"), [
    (InvoiceStatus.DRAFT, InvoiceStatus.ISSUED, None),
    (InvoiceStatus.ISSUED, InvoiceStatus.OVERDUE, None),
    (InvoiceStatus.OVERDUE, InvoiceStatus.PAID, None),
    (InvoiceStatus.DRAFT, InvoiceStatus.PAID, "invoice_transition_forbidden"),
    (InvoiceStatus.PAID, InvoiceStatus.CANCELLED, "invoice_transition_forbidden"),
    (InvoiceStatus.OVERDUE, InvoiceStatus.CANCELLED, "invoice_transition_forbidden")])
def test_invoice_transition_guards(
        current: InvoiceStatus, target: InvoiceStatus, expected: str | None) -> None:
    assert invoice_transition_refusal(current, target) == expected


def test_invoice_overdue_derivation() -> None:
    issued = make_invoice(status=InvoiceStatus.ISSUED, issued_on=date(2027, 2, 1),
                          due_date=date(2027, 3, 3))
    assert issued.status.is_open and not issued.is_overdue_on(date(2027, 3, 3))
    assert issued.is_overdue_on(date(2027, 3, 4))
    assert not make_invoice().is_overdue_on(date(2028, 1, 1))


def test_overdue_status_is_overdue_regardless_of_due_date() -> None:
    flagged = make_invoice(status=InvoiceStatus.OVERDUE, issued_on=date(2027, 2, 1),
                           due_date=date(2027, 3, 3))
    assert flagged.is_overdue_on(date(2027, 2, 2))  # status already says overdue
    assert flagged.status.is_open and flagged.total_minor == flagged.totals.total_minor
