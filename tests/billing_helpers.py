"""Factories for billing tests: tariff, contract, issued units."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from conftest import ACTOR
from order_helpers import PLACED_AT, order_line, place_order, seed_available_unit
from veinline.allocation_store import AllocationStore
from veinline.billing import BillingTerms, Contract, ContractStatus, PriceList, PriceListItem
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
    items = tuple(PriceListItem(component, price) for component, price in (
        (ComponentType.RED_CELLS, 18_250), (ComponentType.PLASMA, 6_400),
        (ComponentType.PLATELETS, 21_000)))
    tariff = PriceList(price_list_id, date(2026, 12, 1), items,
                       irradiated_surcharge_minor=1_150, washed_surcharge_minor=2_300,
                       emergency_delivery_fee_minor=7_500)
    return BillingStore(store).create_price_list(tariff, actor=ACTOR)


_BASE_CONTRACT = Contract("CON-1", "H-1", "PL-2026", BillingTerms(10, 20, 30),
                          date(2026, 12, 1), status=ContractStatus.ACTIVE)


def make_contract(store: Store, contract_id: str = "CON-1", *, actor: str = ACTOR,
                  **overrides: object) -> Contract:
    contract = replace(_BASE_CONTRACT, contract_id=contract_id, **overrides)  # type: ignore[arg-type]
    return BillingStore(store).create_contract(contract, actor=actor)


def domain_tariff() -> PriceList:
    """Standalone tariff for domain tests, effective 2027-01-01."""
    return PriceList("PL-2027", date(2027, 1, 1),
                     (PriceListItem(ComponentType.RED_CELLS, 18_250),
                      PriceListItem(ComponentType.PLASMA, 6_400)),
                     irradiated_surcharge_minor=1_150, washed_surcharge_minor=2_300,
                     emergency_delivery_fee_minor=7_500)


def tariff_and_contract(store: Store) -> Contract:
    make_price_list(store)
    return make_contract(store)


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


def issue_and_return(store: Store) -> None:
    """Emergency issue of U-1/U-2 with U-2 returned accepted next day."""
    issue_emergency_units(store)
    return_unit(store)


def return_unit(store: Store, unit_id: str = "U-2") -> None:
    """Accepted return of an issued unit, the day after issue."""
    ReturnStore(store).record_return(
        unit_id, actor=ACTOR, returned_at=PLACED_AT + timedelta(hours=31),
        seal_intact=True, minimum_celsius=3.0, maximum_celsius=5.0, return_id=f"RET-{unit_id}")
