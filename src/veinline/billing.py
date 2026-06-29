"""Billing invoices, totals, and credit notes.

Price lists, terms, and contracts live in
veinline.billing_contracts and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from veinline.billing_contracts import (
    MAX_DISCOUNT_PERCENT,
    MAX_MINOR_UNITS,
    MAX_PAYMENT_TERMS_DAYS,
    MAX_TAX_PERCENT,
    BillingTerms,
    Contract,
    ContractStatus,
    PriceList,
    PriceListItem,
    contract_transition_refusal,
    format_money,
    parse_contract_status,
    percent_of,
    require_minor_units,
    validate_contract,
    validate_price_list,
    validate_terms,
)
from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import (
    ParseableEnum,
    require_identifier,
    transition_refusal,
)

__all__ = [
    "MAX_DISCOUNT_PERCENT",
    "MAX_MINOR_UNITS",
    "MAX_PAYMENT_TERMS_DAYS",
    "MAX_TAX_PERCENT",
    "BillingTerms",
    "Contract",
    "ContractStatus",
    "CreditNote",
    "Invoice",
    "InvoiceLine",
    "InvoiceLineKind",
    "InvoiceStatus",
    "InvoiceTotals",
    "LineSummary",
    "PriceList",
    "PriceListItem",
    "compute_totals",
    "contract_transition_refusal",
    "credit_note_for",
    "format_money",
    "invoice_transition_refusal",
    "parse_contract_status",
    "parse_invoice_status",
    "percent_of",
    "require_minor_units",
    "summarise_lines",
    "validate_contract",
    "validate_invoice",
    "validate_invoice_line",
    "validate_price_list",
    "validate_terms",
]

class InvoiceStatus(ParseableEnum):
    DRAFT = "draft"
    ISSUED = "issued"
    PAID = "paid"
    OVERDUE = "overdue"
    CANCELLED = "cancelled"

    @property
    def is_open(self) -> bool:
        """Issued and unpaid: counts toward a hospital balance."""
        return self in (InvoiceStatus.ISSUED, InvoiceStatus.OVERDUE)


# Paid and cancelled are terminal. An issued invoice may still be
# cancelled (raised in error) but an overdue one must be paid or
# chased, not quietly voided; overdue itself is entered from issued
# once the due date passes and left only by payment.
_INVOICE_TRANSITIONS: dict[InvoiceStatus, frozenset[InvoiceStatus]] = {
    InvoiceStatus.DRAFT: frozenset({InvoiceStatus.ISSUED, InvoiceStatus.CANCELLED}),
    InvoiceStatus.ISSUED: frozenset(
        {InvoiceStatus.PAID, InvoiceStatus.OVERDUE, InvoiceStatus.CANCELLED}),
    InvoiceStatus.OVERDUE: frozenset({InvoiceStatus.PAID}),
    InvoiceStatus.PAID: frozenset(),
    InvoiceStatus.CANCELLED: frozenset(),
}


def invoice_transition_refusal(current: InvoiceStatus, target: InvoiceStatus) -> str | None:
    return transition_refusal(current, target, _INVOICE_TRANSITIONS, entity="invoice")


def parse_invoice_status(text: str) -> InvoiceStatus:
    return InvoiceStatus.parse(text)


class InvoiceLineKind(ParseableEnum):
    COMPONENT = "component"
    IRRADIATED = "irradiated"
    WASHED = "washed"
    EMERGENCY_DELIVERY = "emergency_delivery"
    CREDIT = "credit"


@dataclass(frozen=True)
class InvoiceLine:
    """One charge element, traced to the issue/unit it prices.

    Lines are stored per unit (and per issue for delivery) so the
    same unit can never be invoiced or credited twice; presentation
    aggregates them per component and surcharge via
    ``summarise_lines``. A credit line carries quantity -1 against a
    positive unit price, so its amount is negative minor units.
    """

    line_id: str
    invoice_id: str
    kind: InvoiceLineKind
    description: str
    quantity: int
    unit_price_minor: int
    amount_minor: int
    component_type: ComponentType | None = None
    issue_id: str | None = None
    unit_id: str | None = None


def validate_invoice_line(line: InvoiceLine) -> InvoiceLine:
    if line.quantity == 0:
        reject("an invoice line quantity must not be zero", "zero_invoice_quantity")
    if line.kind is InvoiceLineKind.CREDIT and line.quantity > 0:
        reject("a credit line quantity is negative", "credit_quantity_positive")
    if line.kind is not InvoiceLineKind.CREDIT and line.quantity < 0:
        reject("only credit lines carry a negative quantity", "charge_quantity_negative")
    require_minor_units(line.unit_price_minor, "unit_price_minor")
    if line.amount_minor != line.quantity * line.unit_price_minor:
        reject(f"line amount {line.amount_minor} is not quantity x unit price",
               "invoice_line_amount_mismatch")
    return replace(line, line_id=require_identifier(line.line_id, "line_id"),
                   invoice_id=require_identifier(line.invoice_id, "invoice_id"),
                   description=line.description.strip())


@dataclass(frozen=True)
class LineSummary:
    """Invoice lines aggregated per kind and component for display."""

    line_kind: InvoiceLineKind
    component_type: ComponentType | None
    total_quantity: int
    total_amount_minor: int


def summarise_lines(lines: tuple[InvoiceLine, ...]) -> tuple[LineSummary, ...]:
    totals: dict[tuple[InvoiceLineKind, ComponentType | None], LineSummary] = {}
    for line in lines:
        key = (line.kind, line.component_type)
        prior = totals.get(key)
        quantity = line.quantity + (prior.total_quantity if prior else 0)
        amount = line.amount_minor + (prior.total_amount_minor if prior else 0)
        totals[key] = LineSummary(line.kind, line.component_type, quantity, amount)
    return tuple(totals[key] for key in sorted(totals, key=lambda item: (
        list(InvoiceLineKind).index(item[0]), item[1].value if item[1] else "")))


@dataclass(frozen=True)
class InvoiceTotals:
    subtotal_minor: int
    discount_minor: int
    tax_minor: int
    total_minor: int


def compute_totals(lines: tuple[InvoiceLine, ...], terms: BillingTerms) -> InvoiceTotals:
    """Exact totals: discount then tax, each rounded half up once.

    Discount and tax apply only to a positive net subtotal; a pure
    credit invoice owes the hospital the full credited amount with
    no discount clawed back and no tax charged on a negative base.
    """
    subtotal = sum(line.amount_minor for line in lines)
    discount = percent_of(subtotal, terms.discount_percent) if subtotal > 0 else 0
    taxable = subtotal - discount
    tax = percent_of(taxable, terms.tax_percent) if taxable > 0 else 0
    return InvoiceTotals(subtotal, discount, tax, taxable + tax)


@dataclass(frozen=True)
class Invoice(Noted):
    """A hospital invoice for one period, terms snapshotted at issue.

    Discount/tax percents and payment terms are copied from the
    contract when the invoice is generated, so later contract edits
    can never reprice an invoice already raised.
    """

    invoice_id: str
    hospital_id: str
    contract_id: str
    period_start: date
    period_end: date
    terms: BillingTerms
    totals: InvoiceTotals
    status: InvoiceStatus = InvoiceStatus.DRAFT
    issued_on: date | None = None
    due_date: date | None = None
    paid_on: date | None = None

    @property
    def total_minor(self) -> int:
        return self.totals.total_minor

    def is_overdue_on(self, on: date) -> bool:
        if self.status is InvoiceStatus.OVERDUE:
            return True
        return (self.status is InvoiceStatus.ISSUED and self.due_date is not None
                and self.due_date < on)


def validate_invoice(invoice: Invoice, lines: tuple[InvoiceLine, ...]) -> Invoice:
    if invoice.period_end < invoice.period_start:
        reject("invoice period_end is before period_start", "invoice_period_inverted")
    if not lines:
        reject("an invoice needs at least one line", "invoice_without_lines")
    expected = compute_totals(lines, invoice.terms)
    if invoice.totals != expected:
        reject(f"invoice totals {invoice.totals} do not match lines {expected}",
               "invoice_totals_mismatch")
    return replace(invoice, invoice_id=require_identifier(invoice.invoice_id, "invoice_id"),
                   hospital_id=require_identifier(invoice.hospital_id, "hospital_id"),
                   contract_id=require_identifier(invoice.contract_id, "contract_id"),
                   notes=invoice.notes.strip())


@dataclass(frozen=True)
class CreditNote:
    """The returned-unit credits carried on one invoice.

    ``credited_minor`` is the positive amount credited back; the
    lines themselves stay negative on the invoice so the net total
    is a plain sum with no special case.
    """

    credit_note_id: str
    source_invoice_id: str
    credited_minor: int
    credit_lines: tuple[InvoiceLine, ...]


def credit_note_for(invoice: Invoice, lines: tuple[InvoiceLine, ...]) -> CreditNote | None:
    credits = tuple(line for line in lines if line.kind is InvoiceLineKind.CREDIT)
    if not credits:
        return None
    return CreditNote(f"{invoice.invoice_id}-CN", invoice.invoice_id,
                      -sum(line.amount_minor for line in credits), credits)
