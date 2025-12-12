"""Hospital contracts and billing in integer minor units.

Money is never a float here: every price, surcharge, fee, and total
is an ``int`` of minor units (pence/cents), so invoice arithmetic is
exact and reproducible. Percentages (contract discount, tax) are
whole percents applied with round-half-up on the minor-unit amount,
the one rounding rule the whole area shares.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import (
    ParseableEnum,
    require_identifier,
    require_int_range,
    transition_refusal,
)

MAX_MINOR_UNITS = 100_000_000
MAX_DISCOUNT_PERCENT = 90
MAX_TAX_PERCENT = 50
MAX_PAYMENT_TERMS_DAYS = 180


def require_minor_units(value: int, field: str, *, minimum: int = 0) -> int:
    """A money amount: a true ``int`` (never bool/float) in range."""
    if type(value) is not int:
        reject(f"{field} must be integer minor units, got {value!r}", f"invalid_{field}")
    return require_int_range(value, field, minimum=minimum, maximum=MAX_MINOR_UNITS)


def percent_of(amount_minor: int, percent: int) -> int:
    """``percent`` of a minor-unit amount, rounded half up, sign kept."""
    scaled = abs(amount_minor) * percent
    rounded = (scaled + 50) // 100
    return -rounded if amount_minor < 0 else rounded


def format_money(amount_minor: int) -> str:
    """Minor units as a plain major.minor string, e.g. ``-12.05``."""
    sign = "-" if amount_minor < 0 else ""
    major, minor = divmod(abs(amount_minor), 100)
    return f"{sign}{major}.{minor:02d}"


@dataclass(frozen=True)
class PriceListItem:
    component_type: ComponentType
    unit_price_minor: int

    @classmethod
    def parse(cls, component_text: str, amount_minor: int) -> PriceListItem:
        return cls(ComponentType.parse(component_text), amount_minor)


@dataclass(frozen=True)
class PriceList:
    """Unit prices from ``effective_from``, plus processing surcharges.

    The irradiated/washed surcharges and the emergency delivery fee
    ride on the price list, not the contract, so a tariff revision
    moves every charge together under one effective date.
    """

    price_list_id: str
    effective_from: date
    items: tuple[PriceListItem, ...]
    irradiated_surcharge_minor: int = 0
    washed_surcharge_minor: int = 0
    emergency_delivery_fee_minor: int = 0

    def price_for(self, component_type: ComponentType) -> int:
        for item in self.items:
            if item.component_type is component_type:
                return item.unit_price_minor
        return reject(f"price list {self.price_list_id} has no {component_type.value} price",
                      "component_not_priced")


def validate_price_list(price_list: PriceList) -> PriceList:
    if not price_list.items:
        reject("a price list needs at least one component price", "price_list_without_items")
    seen = [item.component_type for item in price_list.items]
    if len(set(seen)) != len(seen):
        reject("a component may be priced only once per price list", "duplicate_price_item")
    items = tuple(PriceListItem(priced.component_type,
                                require_minor_units(priced.unit_price_minor, "unit_price_minor"))
                  for priced in price_list.items)
    return replace(
        price_list, price_list_id=require_identifier(price_list.price_list_id, "price_list_id"),
        items=items,
        irradiated_surcharge_minor=require_minor_units(
            price_list.irradiated_surcharge_minor, "irradiated_surcharge_minor"),
        washed_surcharge_minor=require_minor_units(
            price_list.washed_surcharge_minor, "washed_surcharge_minor"),
        emergency_delivery_fee_minor=require_minor_units(
            price_list.emergency_delivery_fee_minor, "emergency_delivery_fee_minor"))


class ContractStatus(ParseableEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    EXPIRED = "expired"
    TERMINATED = "terminated"


# Terminated is terminal; an expired contract may still be formally
# terminated, but never revived — a renewal is a new contract so the
# terms an old invoice was priced under stay unambiguous.
_CONTRACT_TRANSITIONS: dict[ContractStatus, frozenset[ContractStatus]] = {
    ContractStatus.DRAFT: frozenset({ContractStatus.ACTIVE, ContractStatus.TERMINATED}),
    ContractStatus.ACTIVE: frozenset({ContractStatus.EXPIRED, ContractStatus.TERMINATED}),
    ContractStatus.EXPIRED: frozenset({ContractStatus.TERMINATED}),
    ContractStatus.TERMINATED: frozenset(),
}


def contract_transition_refusal(
    current: ContractStatus, target: ContractStatus
) -> str | None:
    return transition_refusal(current, target, _CONTRACT_TRANSITIONS, entity="contract")


def parse_contract_status(text: str) -> ContractStatus:
    return ContractStatus.parse(text)


@dataclass(frozen=True)
class BillingTerms:
    """Discount, tax, and payment terms shared by contract and invoice.

    An invoice snapshots the contract's terms at generation, so the
    same value object travels from contract to invoice unchanged.
    """

    discount_percent: int
    tax_percent: int
    payment_terms_days: int

    def due_date(self, issued_on: date) -> date:
        return issued_on + timedelta(days=self.payment_terms_days)


def validate_terms(terms: BillingTerms) -> BillingTerms:
    return BillingTerms(
        require_int_range(terms.discount_percent, "discount_percent",
                          minimum=0, maximum=MAX_DISCOUNT_PERCENT),
        require_int_range(terms.tax_percent, "tax_percent",
                          minimum=0, maximum=MAX_TAX_PERCENT),
        require_int_range(terms.payment_terms_days, "payment_terms_days",
                          minimum=0, maximum=MAX_PAYMENT_TERMS_DAYS))


@dataclass(frozen=True)
class Contract(Noted):
    """A hospital's commercial terms against one price list."""

    contract_id: str
    hospital_id: str
    price_list_id: str
    terms: BillingTerms
    starts_on: date
    ends_on: date | None = None
    status: ContractStatus = ContractStatus.DRAFT

    def covers(self, period_start: date, period_end: date) -> bool:
        """Whether the contract span covers a whole billing period."""
        if self.starts_on > period_start:
            return False
        return self.ends_on is None or self.ends_on >= period_end


def validate_contract(contract: Contract) -> Contract:
    if contract.ends_on is not None and contract.ends_on < contract.starts_on:
        reject("contract ends_on is before starts_on", "contract_end_before_start")
    return replace(contract, contract_id=require_identifier(contract.contract_id, "contract_id"),
        hospital_id=require_identifier(contract.hospital_id, "hospital_id"),
        price_list_id=require_identifier(contract.price_list_id, "price_list_id"),
        terms=validate_terms(contract.terms), notes=contract.notes.strip())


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
