"""Wastage recording: unit linkage, transitions, audit, refusals."""

from datetime import timedelta

from conftest import ACTOR, refused
from veinline.blood import ComponentType
from veinline.component_records import fetch_unit
from veinline.components import ComponentStatus, DiscardReason
from veinline.store import Store
from veinline.wastage import WastageReason
from veinline.wastage_store import WastageStore
from wastage_helpers import NOW, make_location, seed_wastage_unit


def test_record_broken_unit_discards_it_with_defaults(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-1")
    event = WastageStore(store).record("W-1", "U-1", WastageReason.BROKEN,
                                       wasted_at=NOW, actor=ACTOR)
    assert event.location_id == "FRIDGE-1"  # site copied from the shelf
    assert event.unit_cost_minor == 15_000  # red-cell default cost
    assert event.component_type is ComponentType.RED_CELLS
    unit = fetch_unit(store, "U-1")
    assert unit.status is ComponentStatus.DISCARDED
    assert unit.discard_reason is DiscardReason.BAG_DAMAGE
    assert unit.location_id is None
    actions = [str(row[0]) for row in store.query(
        "SELECT action FROM audit_log WHERE action LIKE 'wastage%' ORDER BY audit_id")]
    assert actions == ["wastage.record", "wastage.recorded"]
    assert WastageStore(store).event_for_unit("U-1") == event


def test_record_expiry_moves_unit_to_expired(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-OLD", expires_in_days=-1)
    event = WastageStore(store).record("W-1", "U-OLD", WastageReason.EXPIRED,
                                       wasted_at=NOW, unit_cost_minor=12_345,
                                       actor=ACTOR)
    assert event.unit_cost_minor == 12_345  # stated cost beats the default
    assert fetch_unit(store, "U-OLD").status is ComponentStatus.EXPIRED


def test_expiry_reason_before_expiry_refused_and_rolled_back(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-1", expires_in_days=5)
    refused("unit_not_expired_yet", lambda: WastageStore(store).record(
        "W-1", "U-1", WastageReason.EXPIRED, wasted_at=NOW, actor=ACTOR))
    assert fetch_unit(store, "U-1").status is ComponentStatus.AVAILABLE
    assert WastageStore(store).list_events() == ()


def test_backfill_event_for_already_discarded_unit(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-1", status="discarded")
    event = WastageStore(store).record(
        "W-1", "U-1", WastageReason.TEMPERATURE_EXCURSION,
        wasted_at=NOW - timedelta(days=1), location_id="FRIDGE-1", actor=ACTOR)
    assert event.reason is WastageReason.TEMPERATURE_EXCURSION
    assert fetch_unit(store, "U-1").status is ComponentStatus.DISCARDED


def test_issued_and_pooled_units_are_not_wastable(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-OUT", status="issued", location_id=None)
    seed_wastage_unit(store, "U-POOL", status="pooled")
    for unit_id in ("U-OUT", "U-POOL"):
        refused("unit_not_wastable", lambda u=unit_id: WastageStore(store).record(
            f"W-{u}", u, WastageReason.BROKEN, wasted_at=NOW, actor=ACTOR))


def test_duplicate_event_and_unit_refused(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-1")
    seed_wastage_unit(store, "U-2")
    wastage = WastageStore(store)
    wastage.record("W-1", "U-1", WastageReason.BROKEN, wasted_at=NOW, actor=ACTOR)
    refused("duplicate_wastage_event", lambda: wastage.record(
        "W-1", "U-2", WastageReason.BROKEN, wasted_at=NOW, actor=ACTOR))
    refused("duplicate_wastage_event", lambda: wastage.record(
        "W-2", "U-1", WastageReason.BROKEN, wasted_at=NOW, actor=ACTOR))


def test_record_refusals_unknown_unit_site_and_blank_actor(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-1")
    wastage = WastageStore(store)
    refused("unit_not_found", lambda: wastage.record(
        "W-1", "U-404", WastageReason.BROKEN, wasted_at=NOW, actor=ACTOR))
    refused("location_not_found", lambda: wastage.record(
        "W-1", "U-1", WastageReason.BROKEN, wasted_at=NOW,
        location_id="FRIDGE-404", actor=ACTOR))
    refused("blank_actor", lambda: wastage.record(
        "W-1", "U-1", WastageReason.BROKEN, wasted_at=NOW, actor="  "))
    refused("wastage_before_creation", lambda: wastage.record(
        "W-1", "U-1", WastageReason.BROKEN,
        wasted_at=NOW - timedelta(days=30), actor=ACTOR))
    assert wastage.list_events() == ()


def test_expired_unit_reason_must_be_expired(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-OLD", status="expired", expires_in_days=-2)
    refused("wastage_reason_mismatch", lambda: WastageStore(store).record(
        "W-1", "U-OLD", WastageReason.BROKEN, wasted_at=NOW, actor=ACTOR))


def test_list_events_filters_by_reason_and_component(store: Store) -> None:
    make_location(store)
    seed_wastage_unit(store, "U-1")
    seed_wastage_unit(store, "U-2", component_type="platelets", blood_group="A+")
    wastage = WastageStore(store)
    wastage.record("W-1", "U-1", WastageReason.BROKEN, wasted_at=NOW, actor=ACTOR)
    wastage.record("W-2", "U-2", WastageReason.OUTDATED_STOCK,
                   wasted_at=NOW + timedelta(hours=1), actor=ACTOR)
    assert [e.event_id for e in wastage.list_events()] == ["W-1", "W-2"]
    assert [e.event_id for e in wastage.list_events(
        reason=WastageReason.OUTDATED_STOCK)] == ["W-2"]
    assert [e.event_id for e in wastage.list_events(
        component_type=ComponentType.PLATELETS)] == ["W-2"]
    assert wastage.event_for_unit("U-404") is None
