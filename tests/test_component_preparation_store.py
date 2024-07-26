"""Preparation repository tests: derive, pool, split, cryoprecipitate."""

from __future__ import annotations

from datetime import timedelta

import pytest

from component_helpers import (
    COLLECTED,
    DAY,
    HOUR,
    PREPARED,
    derive_whole_blood,
    seed_donation_via_sql,
    seed_platelet_parents,
    whole_blood_yields,
)
from conftest import ACTOR, raises_code
from veinline.blood import BloodGroup, ComponentType
from veinline.component_lifecycle import ComponentLifecycle
from veinline.component_records import (
    trace_unit,
    units_for_donation,
)
from veinline.component_store import ComponentStore
from veinline.components import ComponentStatus, ProcessingAction, Units
from veinline.preparation import ComponentYield
from veinline.store import Store


@pytest.fixture()
def preparation(store: Store) -> ComponentStore:
    return ComponentStore(store)


@pytest.fixture()
def lifecycle(store: Store) -> ComponentLifecycle:
    return ComponentLifecycle(store)


@pytest.fixture()
def derived(store: Store) -> Units:
    return derive_whole_blood(store)


def audit_actions(store: Store, entity_id: str) -> list[str]:
    return [row["action"] for row in store.audit_trail("component_unit", entity_id)]


def test_derive_whole_blood(store: Store, preparation: ComponentStore, derived: Units) -> None:
    red, plasma = derived
    assert [unit.unit_id for unit in derived] == ["DON-1-RC1", "DON-1-PLS1"]
    assert (red.status, red.blood_group, red.created_at) == (
        ComponentStatus.QUARANTINED,
        BloodGroup.O_NEG,
        PREPARED,
    )
    assert (red.expires_at, plasma.expires_at) == (COLLECTED + 42 * DAY, COLLECTED + 365 * DAY)
    assert preparation.get_unit("DON-1-RC1") == red
    assert audit_actions(store, "DON-1-RC1") == ["component.derive"]
    donation_audit = store.audit_trail("donation", "DON-1")[-1]
    assert (donation_audit["action"], donation_audit["detail"]) == (
        "donation.processed",
        "DON-1-RC1,DON-1-PLS1",
    )
    with raises_code("donation_already_processed"):
        preparation.derive_components("DON-1", whole_blood_yields(), actor=ACTOR, at=PREPARED)
    assert len(units_for_donation(store, "DON-1")) == 2


def test_derive_apheresis_ids_indexed(store: Store, preparation: ComponentStore) -> None:
    seed_donation_via_sql(
        store, "DON-7", donation_type="plasma_apheresis", volume_ml=600, group=BloodGroup.AB_POS
    )
    yields = (ComponentYield(ComponentType.PLASMA, 280), ComponentYield(ComponentType.PLASMA, 280))
    units = preparation.derive_components("DON-7", yields, actor=ACTOR, at=PREPARED)
    assert [unit.unit_id for unit in units] == ["DON-7-PLS1", "DON-7-PLS2"]
    assert all(unit.blood_group is BloodGroup.AB_POS for unit in units)


@pytest.mark.parametrize(
    "case",
    [
        (None, "NOPE", ACTOR, PREPARED, "donation_not_found"),
        ("discarded", "DON-1", ACTOR, PREPARED, "donation_discarded"),
        ("collected", "DON-1", "  ", PREPARED, "blank_actor"),
        ("collected", "DON-1", ACTOR, COLLECTED - HOUR, "processing_before_collection"),
        (
            "collected",
            "DON-1",
            ACTOR,
            COLLECTED + 24 * HOUR + timedelta(seconds=1),
            "preparation_window_missed",
        ),
    ],
)
def test_derive_refusals(
    store: Store, preparation: ComponentStore, case: tuple[str | None, str, str, object, str]
) -> None:
    seed_status, donation_id, actor, at, code = case
    if seed_status is not None:
        seed_donation_via_sql(store, status=seed_status)
    with raises_code(code):
        preparation.derive_components(donation_id, whole_blood_yields(), actor=actor, at=at)  # type: ignore[arg-type]
    if seed_status is not None:
        assert units_for_donation(store, "DON-1") == ()


def test_derive_at_window_boundary_and_rollback(store: Store, preparation: ComponentStore) -> None:
    seed_donation_via_sql(store)
    bad = (ComponentYield(ComponentType.RED_CELLS, 300), ComponentYield(ComponentType.PLASMA, 260))
    with raises_code("yield_exceeds_donation_volume"):
        preparation.derive_components("DON-1", bad, actor=ACTOR, at=PREPARED)
    assert units_for_donation(store, "DON-1") == ()
    assert store.audit_trail("donation", "DON-1") == ()
    units = preparation.derive_components(
        "DON-1", whole_blood_yields(), actor=ACTOR, at=COLLECTED + 24 * HOUR
    )
    assert len(units) == 2


def test_pool_consumes_parents_and_traces(store: Store, preparation: ComponentStore) -> None:
    parent_ids = seed_platelet_parents(store)
    pool = preparation.pool_platelets(parent_ids, actor=ACTOR, at=PREPARED + DAY)
    assert pool.unit_id.startswith("POOL-")
    assert (pool.donation_id, pool.volume_ml, pool.blood_group) == (None, 240, BloodGroup.A_POS)
    assert pool.expires_at == COLLECTED + HOUR + 7 * DAY
    assert pool.notes == "pool of 4 platelet units"
    for parent_id in parent_ids:
        assert preparation.get_unit(parent_id).status is ComponentStatus.POOLED
        assert audit_actions(store, parent_id)[-1] == "component.pooled"
    trace = trace_unit(store, pool.unit_id)
    assert trace.source_donation_ids == ("DON-1", "DON-2", "DON-3", "DON-4")
    assert {unit.unit_id for unit in trace.ancestors} == set(parent_ids)
    assert trace.descendants == ()
    parent_trace = trace_unit(store, parent_ids[0])
    assert [unit.unit_id for unit in parent_trace.descendants] == [pool.unit_id]


def test_pool_unknown_unit_rolls_back(store: Store, preparation: ComponentStore) -> None:
    parent_ids = seed_platelet_parents(store, 3)
    with raises_code("unit_not_found"):
        preparation.pool_platelets((*parent_ids, "GHOST"), actor=ACTOR, at=PREPARED + DAY)
    assert all(
        preparation.get_unit(pid).status is ComponentStatus.QUARANTINED for pid in parent_ids
    )


def test_split_inherits_state_and_lineage(
    store: Store, preparation: ComponentStore, lifecycle: ComponentLifecycle
) -> None:
    derive_whole_blood(store, status="released")
    lifecycle.release_unit("DON-1-RC1", actor=ACTOR, at=PREPARED)
    children = preparation.split_unit("DON-1-RC1", (135, 140), actor=ACTOR, at=PREPARED + HOUR)
    assert [child.unit_id for child in children] == ["DON-1-RC1-S1", "DON-1-RC1-S2"]
    assert all(child.status is ComponentStatus.AVAILABLE for child in children)
    assert all(child.donation_id == "DON-1" for child in children)
    assert all(child.expires_at == COLLECTED + 42 * DAY for child in children)
    assert preparation.get_unit("DON-1-RC1").status is ComponentStatus.SPLIT
    trace = trace_unit(store, "DON-1-RC1-S1")
    assert [unit.unit_id for unit in trace.ancestors] == ["DON-1-RC1"]
    assert trace.source_donation_ids == ("DON-1",)
    assert audit_actions(store, "DON-1-RC1")[-1] == "component.split"


def test_split_of_split_traces_recursively(
    store: Store, preparation: ComponentStore, derived: Units
) -> None:
    preparation.split_unit("DON-1-RC1", (135, 140), actor=ACTOR, at=PREPARED)
    grandchildren = preparation.split_unit(
        "DON-1-RC1-S2", (65, 70), actor=ACTOR, at=PREPARED + HOUR
    )
    assert grandchildren[0].unit_id == "DON-1-RC1-S2-S1"
    trace = trace_unit(store, "DON-1-RC1-S2-S1")
    assert {unit.unit_id for unit in trace.ancestors} == {"DON-1-RC1", "DON-1-RC1-S2"}
    forward = trace_unit(store, "DON-1-RC1")
    assert {unit.unit_id for unit in forward.descendants} == {
        "DON-1-RC1-S1",
        "DON-1-RC1-S2",
        "DON-1-RC1-S2-S1",
        "DON-1-RC1-S2-S2",
    }


def test_cryoprecipitate_consumes_plasma_as_split(
    store: Store, preparation: ComponentStore, lifecycle: ComponentLifecycle, derived: Units
) -> None:
    lifecycle.process_unit(
        "DON-1-PLS1", ProcessingAction.FREEZE, actor=ACTOR, at=COLLECTED + 6 * HOUR
    )
    cryo = preparation.make_cryoprecipitate("DON-1-PLS1", actor=ACTOR, at=COLLECTED + 30 * DAY)
    assert (cryo.unit_id, cryo.component_type, cryo.volume_ml) == (
        "DON-1-PLS1-CRY1",
        ComponentType.CRYOPRECIPITATE,
        15,
    )
    assert (cryo.frozen_at, cryo.expires_at, cryo.donation_id) == (
        COLLECTED + 30 * DAY,
        COLLECTED + 365 * DAY,
        "DON-1",
    )
    assert preparation.get_unit("DON-1-PLS1").status is ComponentStatus.SPLIT
    relation = store.scalar(
        "SELECT relation FROM component_parents WHERE child_unit_id = ?", (cryo.unit_id,)
    )
    assert relation == "cryo_from_plasma"
    assert audit_actions(store, "DON-1-PLS1")[-1] == "component.consumed_for_cryo"
