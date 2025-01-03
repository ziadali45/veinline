"""Billing domain: minor-unit money, price lists, contracts."""

from __future__ import annotations

from datetime import date

from conftest import refused
from veinline.billing import (
    Contract,
    ContractStatus,
    Invoice,
    InvoiceLine,
    InvoiceLineKind,
    InvoiceStatus,
    PriceList,
    PriceListItem,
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


def price_list(**overrides: object) -> PriceList:
    fields: dict[str, object] = {
        "price_list_id": "PL-2027", "effective_from": date(2027, 1, 1),
        "items": (PriceListItem(ComponentType.RED_CELLS, 18_250),
                  PriceListItem(ComponentType.PLASMA, 6_400)),
        "irradiated_surcharge_minor": 1_150, "washed_surcharge_minor": 2_300,
        "emergency_delivery_fee_minor": 7_500}
    fields.update(overrides)
    return PriceList(**fields)  # type: ignore[arg-type]


def contract(**overrides: object) -> Contract:
    fields: dict[str, object] = {
        "contract_id": "CON-1", "hospital_id": "H-1", "price_list_id": "PL-2027",
        "discount_percent": 10, "tax_percent": 20, "payment_terms_days": 30,
        "starts_on": date(2027, 1, 1)}
    fields.update(overrides)
    return Contract(**fields)  # type: ignore[arg-type]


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
    checked = validate_price_list(price_list(notes="  tariff  "))
    assert checked.notes == "tariff"
    assert checked.price_for(ComponentType.PLASMA) == 6_400
    refused("component_not_priced", lambda: checked.price_for(ComponentType.PLATELETS))
    refused("price_list_without_items", lambda: validate_price_list(price_list(items=())))
    duplicate = (PriceListItem(ComponentType.PLASMA, 1), PriceListItem(ComponentType.PLASMA, 2))
    refused("duplicate_price_item", lambda: validate_price_list(price_list(items=duplicate)))
    refused("unit_price_minor_out_of_range",
            lambda: validate_price_list(price_list(
                items=(PriceListItem(ComponentType.PLASMA, -1),))))
    refused("invalid_irradiated_surcharge_minor",
            lambda: validate_price_list(price_list(irradiated_surcharge_minor=11.5)))
    refused("invalid_washed_surcharge_minor",
            lambda: validate_price_list(price_list(washed_surcharge_minor=True)))


def test_contract_validation_terms_and_coverage() -> None:
    checked = validate_contract(contract(ends_on=date(2027, 12, 31)))
    assert checked.status is ContractStatus.DRAFT
    assert checked.due_date(date(2027, 2, 1)) == date(2027, 3, 3)
    assert checked.covers(date(2027, 1, 1), date(2027, 1, 31))
    assert not checked.covers(date(2026, 12, 1), date(2026, 12, 31))
    assert not checked.covers(date(2027, 12, 1), date(2028, 1, 31))
    assert validate_contract(contract()).covers(date(2030, 1, 1), date(2030, 1, 31))
    refused("contract_end_before_start",
            lambda: validate_contract(contract(ends_on=date(2026, 12, 31))))
    refused("discount_percent_out_of_range",
            lambda: validate_contract(contract(discount_percent=91)))
    refused("tax_percent_out_of_range", lambda: validate_contract(contract(tax_percent=-1)))
    refused("payment_terms_days_out_of_range",
            lambda: validate_contract(contract(payment_terms_days=181)))


def test_contract_transition_guards() -> None:
    assert contract_transition_refusal(ContractStatus.DRAFT, ContractStatus.ACTIVE) is None
    assert contract_transition_refusal(ContractStatus.ACTIVE, ContractStatus.EXPIRED) is None
    assert contract_transition_refusal(ContractStatus.EXPIRED, ContractStatus.TERMINATED) is None
    assert contract_transition_refusal(ContractStatus.DRAFT, ContractStatus.EXPIRED) \
        == "contract_transition_forbidden"
    assert contract_transition_refusal(ContractStatus.TERMINATED, ContractStatus.ACTIVE) \
        == "contract_transition_forbidden"
    assert contract_transition_refusal(ContractStatus.ACTIVE, ContractStatus.ACTIVE) \
        == "contract_status_unchanged"


def line(kind: InvoiceLineKind, quantity: int, price: int, **refs: object) -> InvoiceLine:
    fields: dict[str, object] = {
        "line_id": f"INV-1-{kind.value}-{refs.get('unit_id', 'x')}", "invoice_id": "INV-1",
        "kind": kind, "description": kind.value, "quantity": quantity,
        "unit_price_minor": price, "amount_minor": quantity * price}
    fields.update(refs)
    return InvoiceLine(**fields)  # type: ignore[arg-type]


def sample_lines() -> tuple[InvoiceLine, ...]:
    return (
        line(InvoiceLineKind.COMPONENT, 1, 18_250,
             component_type=ComponentType.RED_CELLS, unit_id="U-1", issue_id="ISS-1"),
        line(InvoiceLineKind.COMPONENT, 1, 18_250,
             component_type=ComponentType.RED_CELLS, unit_id="U-2", issue_id="ISS-1"),
        line(InvoiceLineKind.IRRADIATED, 1, 1_150,
             component_type=ComponentType.RED_CELLS, unit_id="U-1", issue_id="ISS-1"),
        line(InvoiceLineKind.EMERGENCY_DELIVERY, 1, 7_500, issue_id="ISS-1"),
        line(InvoiceLineKind.CREDIT, -1, 18_250,
             component_type=ComponentType.RED_CELLS, unit_id="U-2", issue_id="ISS-1"))


def test_invoice_totals_exact_minor_units() -> None:
    totals = compute_totals(sample_lines(), discount_percent=10, tax_percent=20)
    # subtotal 18250*2 + 1150 + 7500 - 18250 = 26900; discount 2690;
    # taxable 24210; tax 4842; total 29052.
    assert (totals.subtotal_minor, totals.discount_minor) == (26_900, 2_690)
    assert (totals.tax_minor, totals.total_minor) == (4_842, 29_052)


def test_credit_only_invoice_has_no_discount_or_tax() -> None:
    credits = (line(InvoiceLineKind.CREDIT, -1, 6_400,
                    component_type=ComponentType.PLASMA, unit_id="U-9"),)
    totals = compute_totals(credits, discount_percent=10, tax_percent=20)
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
    rendered = [(item.kind.value, item.component_type.value if item.component_type else None,
                 item.quantity, item.amount_minor) for item in summary]
    assert rendered == [("component", "red_cells", 2, 36_500),
                        ("irradiated", "red_cells", 1, 1_150),
                        ("emergency_delivery", None, 1, 7_500),
                        ("credit", "red_cells", -1, -18_250)]


def make_invoice(**overrides: object) -> Invoice:
    totals = compute_totals(sample_lines(), discount_percent=10, tax_percent=20)
    fields: dict[str, object] = {
        "invoice_id": "INV-1", "hospital_id": "H-1", "contract_id": "CON-1",
        "period_start": date(2027, 1, 1), "period_end": date(2027, 1, 31),
        "discount_percent": 10, "tax_percent": 20, "payment_terms_days": 30,
        "subtotal_minor": totals.subtotal_minor, "discount_minor": totals.discount_minor,
        "tax_minor": totals.tax_minor, "total_minor": totals.total_minor}
    fields.update(overrides)
    return Invoice(**fields)  # type: ignore[arg-type]


def test_validate_invoice_and_credit_note() -> None:
    invoice = validate_invoice(make_invoice(), sample_lines())
    note = credit_note_for(invoice, sample_lines())
    assert note is not None
    assert (note.credit_note_id, note.total_minor, len(note.lines)) == ("INV-1-CN", 18_250, 1)
    assert credit_note_for(invoice, sample_lines()[:1]) is None
    refused("invoice_totals_mismatch",
            lambda: validate_invoice(make_invoice(total_minor=1), sample_lines()))
    refused("invoice_period_inverted",
            lambda: validate_invoice(make_invoice(period_end=date(2026, 12, 31)),
                                     sample_lines()))
    refused("invoice_without_lines", lambda: validate_invoice(make_invoice(), ()))


def test_invoice_transitions_and_overdue() -> None:
    assert invoice_transition_refusal(InvoiceStatus.DRAFT, InvoiceStatus.ISSUED) is None
    assert invoice_transition_refusal(InvoiceStatus.ISSUED, InvoiceStatus.OVERDUE) is None
    assert invoice_transition_refusal(InvoiceStatus.OVERDUE, InvoiceStatus.PAID) is None
    assert invoice_transition_refusal(InvoiceStatus.DRAFT, InvoiceStatus.PAID) \
        == "invoice_transition_forbidden"
    assert invoice_transition_refusal(InvoiceStatus.PAID, InvoiceStatus.CANCELLED) \
        == "invoice_transition_forbidden"
    assert invoice_transition_refusal(InvoiceStatus.OVERDUE, InvoiceStatus.CANCELLED) \
        == "invoice_transition_forbidden"
    issued = make_invoice(status=InvoiceStatus.ISSUED, issued_on=date(2027, 2, 1),
                          due_date=date(2027, 3, 3))
    assert issued.status.is_open and not issued.is_overdue_on(date(2027, 3, 3))
    assert issued.is_overdue_on(date(2027, 3, 4))
    assert not make_invoice().is_overdue_on(date(2028, 1, 1))
