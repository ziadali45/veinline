"""Store: SLA definition guards, audit, listing."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from fractions import Fraction

from billing_helpers import make_contract, make_price_list
from conftest import ACTOR, refused
from order_helpers import make_hospital
from sla_helpers import make_definition, seed_sla
from veinline.billing import ContractStatus
from veinline.sla_store import SlaStore
from veinline.store import Store


def test_define_round_trip_audit_and_listing(store: Store) -> None:
    created = seed_sla(store)
    assert created.actor == ACTOR
    assert created.fill_rate_target == Fraction(19, 20)
    assert SlaStore(store).get_definition("SLA-1") == created
    assert [item.sla_id for item in SlaStore(store).list_definitions(
        hospital_id="H-1")] == ["SLA-1"]
    assert SlaStore(store).list_definitions(hospital_id="H-404") == ()
    trail = store.audit_trail("sla", "SLA-1")
    assert [row["action"] for row in trail] == ["sla.define"]
    refused("duplicate_sla", lambda: SlaStore(store).define(
        make_definition(effective_from=date(2027, 1, 1),
                        effective_to=date(2027, 1, 31)), actor=ACTOR))
    refused("sla_overlap", lambda: SlaStore(store).define(
        make_definition(sla_id="SLA-2"), actor=ACTOR))
    refused("sla_not_found", lambda: SlaStore(store).get_definition("SLA-404"))
    refused("blank_actor", lambda: SlaStore(store).define(
        make_definition(sla_id="SLA-3", effective_from=date(2027, 2, 1),
                        effective_to=date(2027, 2, 28)), actor=" "))


def test_define_contract_guards(store: Store) -> None:
    make_hospital(store)
    make_hospital(store, "H-2")
    make_price_list(store)
    make_contract(store, status=ContractStatus.DRAFT)
    refused("sla_contract_not_active", lambda: SlaStore(store).define(
        make_definition(), actor=ACTOR))
    refused("hospital_not_found", lambda: SlaStore(store).define(
        make_definition(hospital_id="H-404"), actor=ACTOR))
    refused("contract_not_found", lambda: SlaStore(store).define(
        make_definition(contract_id="CON-404"), actor=ACTOR))


def test_define_mismatch_and_outside_contract(store: Store) -> None:
    make_hospital(store)
    make_hospital(store, "H-2")
    make_price_list(store)
    make_contract(store, ends_on=date(2026, 12, 31))
    refused("sla_contract_hospital_mismatch", lambda: SlaStore(store).define(
        make_definition(hospital_id="H-2"), actor=ACTOR))
    refused("sla_outside_contract", lambda: SlaStore(store).define(
        make_definition(effective_to=date(2027, 1, 31)), actor=ACTOR))
    refused("sla_outside_contract", lambda: SlaStore(store).define(
        replace(make_definition(), effective_to=None), actor=ACTOR))
    created = SlaStore(store).define(make_definition(), actor=ACTOR)
    assert created.effective_to == date(2026, 12, 31)
