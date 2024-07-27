"""Lifecycle and query tests: process, discard, expire, release, trace."""

from __future__ import annotations

import pytest

from component_helpers import (
    COLLECTED,
    DAY,
    HOUR,
    PREPARED,
    derive_whole_blood,
    make_unit,
    refused,
    seed_donation_via_sql,
    seed_platelet_parents,
    set_donation_status_via_sql,
    whole_blood_yields,
)
from conftest import ACTOR, raises_code
from veinline.blood import BloodGroup, ComponentType
from veinline.component_lifecycle import ComponentLifecycle
from veinline.component_records import (
    ensure_new_unit_id,
    insert_unit,
    list_units,
    trace_unit,
    units_for_donation,
    yield_summary,
)
from veinline.component_store import ComponentStore
from veinline.components import ComponentStatus, DiscardReason, ProcessingAction, Units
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


def test_process_discard_expire_lifecycle(
    store: Store, preparation: ComponentStore, lifecycle: ComponentLifecycle, derived: Units
) -> None:
    done = lifecycle.process_unit(
        "DON-1-RC1", ProcessingAction.IRRADIATE, actor=ACTOR, at=COLLECTED + 10 * DAY
    )
    stored = preparation.get_unit("DON-1-RC1")
    assert (done.expires_at, stored.irradiated_at, stored.expires_at) == (
        COLLECTED + 38 * DAY,
        COLLECTED + 10 * DAY,
        COLLECTED + 38 * DAY,
    )
    assert audit_actions(store, "DON-1-RC1")[-1] == "component.irradiate"
    with raises_code("discard_notes_required"):
        lifecycle.discard_unit("DON-1-PLS1", DiscardReason.OTHER, actor=ACTOR)
    discarded = lifecycle.discard_unit(
        "DON-1-PLS1", DiscardReason.CLOTTED, actor=ACTOR, notes="clot in line"
    )
    assert (discarded.status, discarded.discard_reason, discarded.notes) == (
        ComponentStatus.DISCARDED,
        DiscardReason.CLOTTED,
        "clot in line",
    )
    with raises_code("invalid_component_transition"):
        lifecycle.discard_unit("DON-1-PLS1", DiscardReason.CLOTTED, actor=ACTOR)
    assert audit_actions(store, "DON-1-PLS1")[-1] == "component.discard"
    with raises_code("unit_not_expired_yet"):
        lifecycle.expire_unit("DON-1-RC1", actor=ACTOR, at=COLLECTED + 37 * DAY)
    expired = lifecycle.expire_unit("DON-1-RC1", actor=ACTOR, at=COLLECTED + 38 * DAY)
    assert expired.status is ComponentStatus.EXPIRED
    with raises_code("invalid_component_transition"):
        lifecycle.expire_unit("DON-1-RC1", actor=ACTOR, at=COLLECTED + 43 * DAY)


def test_release_blocked_until_donation_released(
    store: Store, lifecycle: ComponentLifecycle, derived: Units
) -> None:
    for status in (None, "quarantined"):
        if status:
            set_donation_status_via_sql(store, "DON-1", status)
        with raises_code("donation_not_released"):
            lifecycle.release_unit("DON-1-RC1", actor=ACTOR, at=PREPARED)
    set_donation_status_via_sql(store, "DON-1", "released")
    assert (
        lifecycle.release_unit("DON-1-RC1", actor=ACTOR, at=PREPARED).status
        is ComponentStatus.AVAILABLE
    )
    with raises_code("invalid_component_transition"):
        lifecycle.release_unit("DON-1-RC1", actor=ACTOR, at=PREPARED)
    assert audit_actions(store, "DON-1-RC1")[-1] == "component.release"


def test_release_expired_and_orphan_refused(store: Store, lifecycle: ComponentLifecycle) -> None:
    derive_whole_blood(store, status="released")
    with raises_code("component_expired"):
        lifecycle.release_unit("DON-1-RC1", actor=ACTOR, at=COLLECTED + 42 * DAY)
    assert lifecycle.release_unit("DON-1-PLS1", actor=ACTOR).status is ComponentStatus.AVAILABLE
    insert_unit(store, make_unit("ORPHAN-1", donation_id=None))
    refused("no_source_donation", lambda: lifecycle.release_unit("ORPHAN-1", actor=ACTOR))


def test_pool_and_split_child_release(
    store: Store, preparation: ComponentStore, lifecycle: ComponentLifecycle
) -> None:
    parent_ids = seed_platelet_parents(store)
    pool = preparation.pool_platelets(parent_ids, actor=ACTOR, at=PREPARED + DAY)
    for donation_id in ("DON-1", "DON-2", "DON-3"):
        set_donation_status_via_sql(store, donation_id, "released")
    with raises_code("donation_not_released"):
        lifecycle.release_unit(pool.unit_id, actor=ACTOR, at=PREPARED + DAY)
    set_donation_status_via_sql(store, "DON-4", "released")
    assert lifecycle.release_unit(pool.unit_id, actor=ACTOR, at=PREPARED + DAY).status is (
        ComponentStatus.AVAILABLE
    )
    seed_donation_via_sql(store, "DON-9", donor_id="D-9")
    preparation.derive_components("DON-9", whole_blood_yields(), actor=ACTOR, at=PREPARED)
    preparation.split_unit("DON-9-RC1", (135, 140), actor=ACTOR, at=PREPARED)
    with raises_code("donation_not_released"):
        lifecycle.release_unit("DON-9-RC1-S1", actor=ACTOR, at=PREPARED)
    set_donation_status_via_sql(store, "DON-9", "released")
    assert (
        lifecycle.release_unit("DON-9-RC1-S1", actor=ACTOR, at=PREPARED).status
        is ComponentStatus.AVAILABLE
    )


def _seed_two_donations(store: Store) -> None:
    derive_whole_blood(store, platelet_ml=60)
    derive_whole_blood(
        store, "DON-2", group=BloodGroup.A_POS, donor_id="D-2", collected_at=COLLECTED + HOUR
    )


def test_list_units_filters_and_paging(store: Store) -> None:
    _seed_two_donations(store)
    everything = list_units(store)
    assert [unit.unit_id for unit in everything[:2]] == ["DON-1-PLT1", "DON-1-RC1"]
    assert [u.unit_id for u in list_units(store, component_type=ComponentType.PLATELETS)] == [
        "DON-1-PLT1"
    ]
    assert {u.donation_id for u in list_units(store, blood_group=BloodGroup.A_POS)} == {"DON-2"}
    assert len(list_units(store, status=ComponentStatus.QUARANTINED)) == 5
    assert len(list_units(store, donation_id="DON-2")) == 2
    soon = list_units(store, expiring_before=COLLECTED + 30 * DAY)
    assert [unit.unit_id for unit in soon] == ["DON-1-PLT1"]
    page = list_units(store, limit=2, offset=2)
    assert [unit.unit_id for unit in page] == [everything[2].unit_id, everything[3].unit_id]
    refused("bad_page", lambda: list_units(store, limit=0))


def test_unknown_lookups(store: Store, preparation: ComponentStore) -> None:
    refused("donation_not_found", lambda: units_for_donation(store, "GHOST"))
    refused("unit_not_found", lambda: trace_unit(store, "GHOST"))
    refused("unit_not_found", lambda: preparation.get_unit("GHOST"))


def test_yield_summary(store: Store, lifecycle: ComponentLifecycle) -> None:
    empty = yield_summary(store)
    assert (empty.total_units, empty.total_volume_ml) == (0, 0)
    assert (empty.by_type_and_status, empty.discards_by_reason) == ((), ())
    _seed_two_donations(store)
    lifecycle.discard_unit("DON-1-PLT1", DiscardReason.CLOTTED, actor=ACTOR)
    lifecycle.discard_unit("DON-2-RC1", DiscardReason.BAG_DAMAGE, actor=ACTOR)
    summary = yield_summary(store)
    assert (summary.total_units, summary.total_volume_ml) == (5, 280 + 190 + 60 + 280 + 250)
    by_key = {
        (row.component_type, row.status): (row.unit_count, row.volume_ml)
        for row in summary.by_type_and_status
    }
    assert by_key[(ComponentType.RED_CELLS, ComponentStatus.QUARANTINED)] == (1, 280)
    assert by_key[(ComponentType.RED_CELLS, ComponentStatus.DISCARDED)] == (1, 280)
    assert by_key[(ComponentType.PLASMA, ComponentStatus.QUARANTINED)] == (2, 440)
    assert summary.discards_by_reason == ((DiscardReason.BAG_DAMAGE, 1), (DiscardReason.CLOTTED, 1))


def test_generated_id_collision_and_length(store: Store, preparation: ComponentStore) -> None:
    seed_donation_via_sql(store)
    insert_unit(store, make_unit("DON-1-RC1", donation_id=None))
    with raises_code("duplicate_unit_id"):
        preparation.derive_components("DON-1", whole_blood_yields(), actor=ACTOR, at=PREPARED)
    assert units_for_donation(store, "DON-1") == ()
    refused("unit_id_too_long", lambda: ensure_new_unit_id(store, "X" * 65))
    assert ensure_new_unit_id(store, "DON-9-RC1") == "DON-9-RC1"
