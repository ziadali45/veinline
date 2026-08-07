"""Modification persistence: lifecycle, unit writes, aliquot children."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, audit_values, refused, seed_donation, seed_unit
from veinline import modification as md
from veinline.blood import ComponentType
from veinline.component_store import ComponentStore
from veinline.components import ComponentStatus
from veinline.modification_store import ModificationStore
from veinline.store import Store

COLLECTED = NOW - timedelta(days=4)
EXPIRES = NOW + timedelta(days=20)


def seeded(store: Store, unit_id: str = "U-1", **changes: object) -> ModificationStore:
    seed_donation(store, collected_at=COLLECTED)
    seed_unit(store, unit_id, "DON-1", status="available",
              collected_at=COLLECTED, expires_at=EXPIRES, **changes)  # type: ignore[arg-type]
    return ModificationStore(store)


def order(order_id: str = "MO-1", unit_id: str = "U-1",
          kind: md.ModificationType = md.ModificationType.IRRADIATION,
          **changes: object) -> md.ModificationOrder:
    values: dict[str, object] = {
        "order_id": order_id, "unit_id": unit_id,
        "component_type": ComponentType.RED_CELLS, "modification_type": kind,
        "requested_by": ACTOR, "requested_at": NOW, "collected_at": COLLECTED,
        "original_expires_at": EXPIRES, "parent_volume_ml": 280, "dose_gy": 25}
    values.update(changes)
    return md.ModificationOrder(**values)  # type: ignore[arg-type]


def drive(area: ModificationStore, order_id: str = "MO-1",
          **complete: object) -> md.ModificationOrder:
    area.approve(order_id, actor="tech-1", at=NOW)
    area.start(order_id, actor="tech-1", at=NOW)
    return area.complete(order_id, actor="tech-1", at=NOW, **complete)  # type: ignore[arg-type]


def test_irradiation_completion_caps_unit_and_audits(store: Store) -> None:
    area = seeded(store)
    stored = area.request(order(), at=NOW, actor=ACTOR)
    assert stored.status is md.OrderStatus.REQUESTED
    done = drive(area)
    assert done.modified_expires_at == EXPIRES  # sooner than NOW + 28 days
    unit = ComponentStore(store).get_unit("U-1")
    assert unit.irradiated_at == NOW and unit.expires_at == EXPIRES
    actions = audit_values(store, "action")
    assert "modification.applied" in actions
    assert area.get("MO-1").completed_by == "tech-1"
    assert area.standing("MO-1", at=NOW).reason_codes == ("order_closed",)


def test_aliquoting_writes_children_and_splits_parent(store: Store) -> None:
    area = seeded(store)
    area.request(order(kind=md.ModificationType.ALIQUOTING, dose_gy=0,
                       aliquot_volumes_ml=(50, 50, 50, 50, 60),
                       open_system=True), at=NOW, actor=ACTOR)
    done = drive(area)
    assert done.residual_ml == 20
    assert done.modified_expires_at == NOW + timedelta(hours=24)
    children = area.aliquots("MO-1")
    assert [child.volume_ml for child in children] == [50, 50, 50, 50, 60]
    assert sum(child.volume_ml for child in children) + done.residual_ml == 280
    units = ComponentStore(store)
    assert units.get_unit("U-1").status is ComponentStatus.SPLIT
    child = units.get_unit("MO-1-A5")
    assert child.parent_unit_id == "U-1" and child.volume_ml == 60
    assert child.expires_at == NOW + timedelta(hours=24)
    assert child.status is ComponentStatus.AVAILABLE
    summary = area.summary(at=NOW)
    assert summary.aliquots == 5 and summary.aliquot_volume_ml == 260
    assert summary.residual_ml == 20 and summary.open_orders == 0
    assert summary.by_status == {"completed": 1}
    assert summary.by_type == {"aliquoting": 1}


def test_washing_volume_and_leukodepletion_apply(store: Store) -> None:
    area = seeded(store)
    seed_unit(store, "U-2", "DON-1", status="available",
              collected_at=COLLECTED, expires_at=EXPIRES)
    seed_unit(store, "U-3", "DON-1", status="available",
              collected_at=COLLECTED, expires_at=EXPIRES)
    area.request(order(kind=md.ModificationType.WASHING, dose_gy=0,
                       wash_cycles=2), at=NOW, actor=ACTOR)
    washed = drive(area)
    assert washed.modified_expires_at == NOW + timedelta(hours=24)
    assert ComponentStore(store).get_unit("U-1").washed_at == NOW
    area.request(order("MO-2", "U-2", md.ModificationType.VOLUME_REDUCTION,
                       dose_gy=0, target_volume_ml=140), at=NOW, actor=ACTOR)
    drive(area, "MO-2")
    reduced = ComponentStore(store).get_unit("U-2")
    assert reduced.volume_ml == 140 and reduced.expires_at == EXPIRES
    area.request(order("MO-3", "U-3",
                       md.ModificationType.LEUKODEPLETION_POST_STORAGE,
                       dose_gy=0, filter_lot="F-1"), at=NOW, actor=ACTOR)
    done = drive(area, "MO-3", residual_leukocytes=500_000)
    assert done.residual_leukocytes == 500_000
    assert ComponentStore(store).get_unit("U-3").expires_at == \
        NOW + timedelta(hours=24)
    summary = area.summary(at=NOW + timedelta(days=21))
    assert summary.by_status == {"completed": 3}
    assert summary.overdue_open == 0


def test_request_refusals_and_open_order_guard(store: Store) -> None:
    area = seeded(store)
    refused("modification_requester_mismatch",
            lambda: area.request(order(), at=NOW, actor="tech-1"))
    refused("blank_actor", lambda: area.request(order(), at=NOW, actor=" "))
    refused("unit_not_found", lambda: area.request(
        order(unit_id="U-9"), at=NOW, actor=ACTOR))
    area.request(order(), at=NOW, actor=ACTOR)
    refused("duplicate_modification_order",
            lambda: area.request(order(), at=NOW, actor=ACTOR))
    refused("modification_order_already_open", lambda: area.request(
        order("MO-2", kind=md.ModificationType.WASHING, dose_gy=0,
              wash_cycles=1), at=NOW, actor=ACTOR))
    refused("modification_order_not_found", lambda: area.get("MO-9"))
    refused("modification_self_approval",
            lambda: area.approve("MO-1", actor=ACTOR, at=NOW))
    assert [item.order_id for item in area.list_orders(
        status=md.OrderStatus.REQUESTED, unit_id="U-1")] == ["MO-1"]
    assert area.list_orders(
        modification_type=md.ModificationType.WASHING) == ()
    assert area.aliquots("MO-1") == ()
    assert area.standing("MO-1", at=NOW).actionable


def test_reject_cancel_and_changed_unit_guard(store: Store) -> None:
    area = seeded(store)
    seed_unit(store, "U-2", "DON-1", status="available",
              collected_at=COLLECTED, expires_at=EXPIRES)
    area.request(order(), at=NOW, actor=ACTOR)
    rejected = area.reject("MO-1", actor="tech-1", at=NOW, reason="not indicated")
    assert rejected.status is md.OrderStatus.REJECTED
    area.request(order("MO-2", "U-2"), at=NOW, actor=ACTOR)
    cancelled = area.cancel("MO-2", actor=ACTOR, at=NOW, reason="discharged")
    assert cancelled.decision_reason == "discharged"
    area.request(order("MO-3", "U-2"), at=NOW, actor=ACTOR)
    area.approve("MO-3", actor="tech-1", at=NOW)
    area.start("MO-3", actor="tech-1", at=NOW)
    store.execute("UPDATE component_units SET volume_ml = 279"
                  " WHERE unit_id = ?", ("U-2",))
    refused("modification_unit_changed",
            lambda: area.complete("MO-3", actor="tech-1", at=NOW))
    summary = area.summary(at=NOW + timedelta(days=21))
    assert summary.open_orders == 1 and summary.overdue_open == 1
