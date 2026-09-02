"""Billing money, price lists, terms, and contracts.

Split from veinline.billing, which keeps invoices, totals, and
credit notes and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from veinline import validation
from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.records import Noted

MAX_MINOR_UNITS = 100_000_000


MAX_DISCOUNT_PERCENT = 90


MAX_TAX_PERCENT = 50


MAX_PAYMENT_TERMS_DAYS = 180


def require_minor_units(value: int, field: str, *, minimum: int = 0) -> int:
    """A money amount: a true ``int`` (never bool/float) in range."""
    if type(value) is not int:
        reject(f"{field} must be integer minor units, got {value!r}", f"invalid_{field}")
    return validation.require_int_range(value, field, minimum=minimum, maximum=MAX_MINOR_UNITS)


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
        price_list,
        price_list_id=validation.require_identifier(price_list.price_list_id, "price_list_id"),
        items=items,
        irradiated_surcharge_minor=require_minor_units(
            price_list.irradiated_surcharge_minor, "irradiated_surcharge_minor"),
        washed_surcharge_minor=require_minor_units(
            price_list.washed_surcharge_minor, "washed_surcharge_minor"),
        emergency_delivery_fee_minor=require_minor_units(
            price_list.emergency_delivery_fee_minor, "emergency_delivery_fee_minor"))


class ContractStatus(validation.ParseableEnum):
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
    return validation.transition_refusal(current, target, _CONTRACT_TRANSITIONS, entity="contract")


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
        validation.require_int_range(terms.discount_percent, "discount_percent",
                          minimum=0, maximum=MAX_DISCOUNT_PERCENT),
        validation.require_int_range(terms.tax_percent, "tax_percent",
                          minimum=0, maximum=MAX_TAX_PERCENT),
        validation.require_int_range(terms.payment_terms_days, "payment_terms_days",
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
    return replace(
        contract, contract_id=validation.require_identifier(contract.contract_id, "contract_id"),
        hospital_id=validation.require_identifier(contract.hospital_id, "hospital_id"),
        price_list_id=validation.require_identifier(contract.price_list_id, "price_list_id"),
        terms=validate_terms(contract.terms), notes=contract.notes.strip())


