"""Inventory optimisation store: recorded policies and audit."""

from datetime import datetime, timezone
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from veinline.blood import BloodGroup, ComponentType
from veinline.inventory_opt_store import InventoryOptStore
from veinline.store import Store
from wastage_helpers import make_location, seed_issued_unit, seed_wastage_unit

RC, O_NEG = ComponentType.RED_CELLS, BloodGroup.O_NEG


def seed_cell(store: Store) -> None:
    """Demand [0, 2, 0, 2] over Dec 20-23; shelf 4 O- plus 3 A+."""
    make_location(store)
    for index, day in enumerate((21, 21, 23, 23)):
        seed_issued_unit(store, f"U-ISS-{index}",
                         issued_at=datetime(2026, 12, day, 10, tzinfo=timezone.utc))
    for index in range(4):
        seed_wastage_unit(store, f"U-SHELF-{index}")
    for index in range(3):
        seed_wastage_unit(store, f"U-APLUS-{index}", blood_group="A+")


def test_record_par_exact_snapshot_and_audit(store: Store) -> None:
    seed_cell(store)
    result = InventoryOptStore(store).record_par(
        "POL-1", RC, O_NEG, at=NOW, history_days=4, lead_days=2, review_days=3,
        actor=ACTOR, notes="  winter policy ")
    record = result.record
    assert store.schema_version >= 40
    assert (record.mean_daily, record.variance_daily) == (Fraction(1), Fraction(1))
    assert (record.safety_stock, record.reorder_point, record.order_up_to) == (4, 5, 9)
    assert record.available_units == 4 and record.below_par
    assert record.notes == "winter policy" and record.actor == ACTOR
    assert result.assessment.shortfall_units == 5
    # O- red cells have no substitutes; the A+ shelf cannot cover.
    assert result.substitution.substitute_units == 0
    assert result.substitution.incompatible_units == 3
    assert result.substitution.total_cover_days == Fraction(4)
    rows = store.query("SELECT action, entity_type, actor FROM audit_log"
                       " WHERE action LIKE 'inventory_opt%'")
    assert [(row["action"], row["entity_type"], row["actor"]) for row in rows] == [
        ("inventory_opt.par_recorded", "inventory_opt", ACTOR)]
    assert InventoryOptStore(store).get_policy("POL-1") == record
    assert InventoryOptStore(store).list_policies(blood_group=O_NEG) == (record,)
    assert InventoryOptStore(store).list_policies(
        component_type=ComponentType.PLASMA) == ()


def test_record_par_refusals_leave_no_record(store: Store) -> None:
    seed_cell(store)
    opt = InventoryOptStore(store)
    opt.record_par("POL-1", RC, O_NEG, at=NOW, history_days=4, actor=ACTOR)
    refused("duplicate_policy", lambda: opt.record_par(
        "POL-1", RC, O_NEG, at=NOW, history_days=4, actor=ACTOR))
    refused("unknown_service_level", lambda: opt.record_par(
        "POL-2", RC, O_NEG, at=NOW, history_days=4,
        service_level=Fraction(96, 100), actor=ACTOR))
    refused("blank_actor", lambda: opt.record_par(
        "POL-3", RC, O_NEG, at=NOW, history_days=4, actor=" "))
    refused("policy_not_found", lambda: opt.get_policy("POL-9"))
    assert [policy.policy_id for policy in opt.list_policies()] == ["POL-1"]
