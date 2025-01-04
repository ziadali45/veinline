"""Factories for billing tests: tariff, contract, issued units."""

from __future__ import annotations

from datetime import date, timedelta

from conftest import ACTOR
from order_helpers import PLACED_AT, order_line, place_order, seed_available_unit
from veinline.allocation_store import AllocationStore
from veinline.billing import Contract, ContractStatus, PriceList, PriceListItem
from veinline.billing_store import BillingStore
from veinline.blood import ComponentType
from veinline.crossmatch import CrossmatchResult
from veinline.crossmatch_store import CrossmatchStore
from veinline.issue_store import IssueStore
from veinline.orders import Urgency
from veinline.return_store import ReturnStore
from veinline.store import Store
from veinline.timeutil import format_datetime

PERIOD_START = date(2026, 12, 1)
PERIOD_END = date(2026, 12, 31)


def make_price_list(store: Store, price_list_id: str = "PL-2026") -> PriceList:
    tariff = PriceList(
        price_list_id, date(2026, 12, 1),
        (PriceListItem(ComponentType.RED_CELLS, 18_250),
         PriceListItem(ComponentType.PLASMA, 6_400),
         PriceListItem(ComponentType.PLATELETS, 21_000)),
        irradiated_surcharge_minor=1_150, washed_surcharge_minor=2_300,
        emergency_delivery_fee_minor=7_500)
    return BillingStore(store).create_price_list(tariff, actor=ACTOR)


def make_contract(store: Store, contract_id: str = "CON-1", **overrides: object) -> Contract:
    fields: dict[str, object] = {
        "contract_id": contract_id, "hospital_id": "H-1", "price_list_id": "PL-2026",
        "discount_percent": 10, "tax_percent": 20, "payment_terms_days": 30,
        "starts_on": date(2026, 12, 1), "status": ContractStatus.ACTIVE}
    fields.update(overrides)
    return BillingStore(store).create_contract(Contract(**fields), actor=ACTOR)  # type: ignore[arg-type]


def issue_emergency_units(store: Store, quantity: int = 2) -> str:
    """Emergency issue ISS-1; U-1 irradiated+washed, the rest plain."""
    at = PLACED_AT + timedelta(hours=2)
    for index in range(quantity):
        seed_available_unit(store, f"U-{index + 1}", group="A+")
    processed = format_datetime(PLACED_AT - timedelta(days=1))
    store.execute("UPDATE component_units SET irradiated_at = ?, washed_at = ?"
                  " WHERE unit_id = 'U-1'", (processed, processed))
    place_order(store, (order_line(quantity=quantity, irradiated_required=False),),
                urgency=Urgency.EMERGENCY)
    outcome = AllocationStore(store).allocate_order("ORD-1", actor=ACTOR, at=at)
    for allocation in outcome.allocations:
        CrossmatchStore(store).record_crossmatch(
            allocation.allocation_id, result=CrossmatchResult.COMPATIBLE,
            performed_at=at, performed_by="tech-1", actor=ACTOR, now=at)
    IssueStore(store).issue_order("ORD-1", actor=ACTOR, at=at, issue_id="ISS-1")
    return "ISS-1"


def return_unit(store: Store, unit_id: str = "U-2") -> None:
    """Accepted return of an issued unit, five hours after issue."""
    ReturnStore(store).record_return(
        unit_id, actor=ACTOR, returned_at=PLACED_AT + timedelta(hours=7),
        seal_intact=True, minimum_celsius=3.0, maximum_celsius=5.0, return_id=f"RET-{unit_id}")
