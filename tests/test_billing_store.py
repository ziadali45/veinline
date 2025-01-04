"""Billing persistence: price lists and contracts."""

from __future__ import annotations

from datetime import date

from billing_helpers import PERIOD_END, PERIOD_START, make_contract, make_price_list
from conftest import ACTOR, refused
from order_helpers import make_hospital
from veinline.billing import Contract, ContractStatus, PriceList, PriceListItem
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
