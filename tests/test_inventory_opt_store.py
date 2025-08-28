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


def seeded_opt(store: Store) -> InventoryOptStore:
    seed_cell(store)
    return InventoryOptStore(store)


def record_default(opt: InventoryOptStore) -> None:
    opt.record_par("POL-1", RC, O_NEG, at=NOW, history_days=4, lead_days=2,
                   review_days=3, actor=ACTOR)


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
    opt = seeded_opt(store)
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


def test_simulate_run_stores_exact_rates_and_audit(store: Store) -> None:
    opt = seeded_opt(store)
    record_default(opt)
    result = opt.simulate_run("SIM-1", "POL-1", at=NOW, shelf_life_days=35,
                              actor=ACTOR)
    record = result.record
    assert (record.opening_units, record.history_days) == (4, 4)  # policy snapshot
    assert (record.total_demand, record.fulfilled_units, record.unmet_units) == (4, 4, 0)
    assert (record.orders_placed, record.units_ordered, record.closing_units) == (1, 7, 0)
    assert record.fill_rate == Fraction(1) and record.wastage_rate == Fraction(0)
    assert record.average_closing_units == Fraction(2)
    assert [day.closing_units for day in result.run.trace] == [4, 2, 2, 0]
    assert opt.list_simulations(policy_id="POL-1") == (record,)
    assert opt.list_simulations(policy_id="POL-9") == ()
    actions = [row["action"] for row in store.query(
        "SELECT action FROM audit_log WHERE action LIKE 'inventory_opt%'"
        " ORDER BY audit_id")]
    assert actions == ["inventory_opt.par_recorded", "inventory_opt.simulated"]


def test_simulate_run_stockout_and_refusals(store: Store) -> None:
    opt = seeded_opt(store)
    record_default(opt)
    empty = opt.simulate_run("SIM-1", "POL-1", at=NOW, shelf_life_days=35,
                             opening_units=0, actor=ACTOR)
    assert (empty.record.unmet_units, empty.record.stockout_days) == (4, 2)
    assert empty.record.fill_rate == Fraction(0) and empty.run.had_stockout
    refused("duplicate_simulation", lambda: opt.simulate_run(
        "SIM-1", "POL-1", at=NOW, shelf_life_days=35, actor=ACTOR))
    refused("policy_not_found", lambda: opt.simulate_run(
        "SIM-2", "POL-9", at=NOW, shelf_life_days=35, actor=ACTOR))
    refused("shelf_life_days_out_of_range", lambda: opt.simulate_run(
        "SIM-3", "POL-1", at=NOW, shelf_life_days=0, actor=ACTOR))
    assert len(opt.list_simulations()) == 1


def test_age_profiles_cells_expired_and_freshness(store: Store) -> None:
    opt = seeded_opt(store)
    seed_wastage_unit(store, "U-OLD", collected_days_ago=40, expires_in_days=-5)
    seed_wastage_unit(store, "U-PLT", component_type="platelets",
                      collected_days_ago=1, expires_in_days=6)
    profiles = opt.age_profiles(at=NOW)
    assert [(cell.component_type, cell.blood_group) for cell in profiles] == [
        (ComponentType.PLATELETS, O_NEG), (RC, BloodGroup.A_POS), (RC, O_NEG)]
    red = profiles[2].profile
    # 4 shelf units age 10 of 30 (mid); U-OLD age 40 of 35 (expired).
    assert (red.total_units, red.mid, red.expired) == (5, 4, 1)
    assert red.mean_age_days == Fraction(16)
    assert red.freshness_index == Fraction(8, 15)  # (4 * 2/3 + 0) / 5
    assert profiles[2].expired_unit_ids == ("U-OLD",)
    assert profiles[2].oldest_unit_id == "U-OLD"
    platelet = profiles[0].profile
    assert (platelet.fresh, platelet.freshness_index) == (1, Fraction(6, 7))
    only_red = opt.age_profiles(at=NOW, component_type=RC, blood_group=O_NEG)
    assert len(only_red) == 1 and only_red[0].profile.total_units == 5
    assert opt.age_profiles(at=NOW, component_type=ComponentType.PLASMA) == ()


def test_zero_lead_policy_and_future_collection_refused(store: Store) -> None:
    opt = seeded_opt(store)
    opt.record_par("POL-Z", RC, O_NEG, at=NOW, history_days=4, lead_days=0,
                   review_days=3, actor=ACTOR)
    refused("simulation_needs_lead_time", lambda: opt.simulate_run(
        "SIM-Z", "POL-Z", at=NOW, shelf_life_days=35, actor=ACTOR))
    seed_wastage_unit(store, "U-FUTURE", collected_days_ago=-2, expires_in_days=30)
    refused("collected_in_future", lambda: opt.age_profiles(at=NOW))
