"""Fractionation store: pool assembly, shipment, yield, lookback, summary."""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction

from conftest import ACTOR, refused
from fractionation_helpers import ASSEMBLED, COLLECTED, HOLD_ENDS, seed_plasma
from veinline import fractionation as frac
from veinline.component_store import ComponentStore
from veinline.components import ComponentStatus
from veinline.fractionation_store import FractionationStore, PoolOutcome, ShipmentOutcome
from veinline.store import Store


def test_assemble_pool_consumes_units_and_snapshots_members(store: Store) -> None:
    seed_plasma(store, 1)
    seed_plasma(store, 2, volume_ml=250, collected_at=COLLECTED + timedelta(days=5),
                frozen_hours=30)
    outcome = FractionationStore(store).assemble_pool("POOL-1", ("PLS-1", "PLS-2"), 500,
        at=ASSEMBLED, actor=ACTOR)
    pool = outcome.pool
    assert pool.plasma_class is frac.PlasmaClass.RECOVERED
    assert pool.status is frac.PoolStatus.ASSEMBLED
    assert (pool.total_volume_ml, pool.unit_count, outcome.shortfall_ml) == (470, 2, 30)
    assert pool.hold_until == HOLD_ENDS + timedelta(days=5)
    assert outcome.assessment.held_at(ASSEMBLED)
    assert not outcome.assessment.held_at(pool.hold_until)
    members = FractionationStore(store).members_for("POOL-1")
    assert [(m.unit_id, m.donation_id, m.donor_id, m.volume_ml, m.grade) for m in members] == [
        ("PLS-1", "DON-1", "D-1", 220, frac.FreezeGrade.FRESH_FROZEN),
        ("PLS-2", "DON-2", "D-2", 250, frac.FreezeGrade.FROZEN)]
    units = ComponentStore(store)
    assert units.get_unit("PLS-1").status is ComponentStatus.POOLED
    assert FractionationStore(store).list_pools() == (pool,)
    assert FractionationStore(store).list_pools(status=frac.PoolStatus.SHIPPED) == ()
    audit = store.query("SELECT action, detail FROM audit_log WHERE entity_id = 'POOL-1'")
    assert [(row["action"], "shortfall 30ml" in row["detail"]) for row in audit] == [
        ("fractionation.pool_assembled", True)]


def test_assemble_refuses_ineligible_and_mixed_units(store: Store) -> None:
    seed_plasma(store, 1, skip_marker="hiv_nat")
    seed_plasma(store, 2, donation_type="plasma_apheresis")
    seed_plasma(store, 3, reactive_marker="hcv_nat")
    seed_plasma(store, 4, frozen_hours=100)
    pools = FractionationStore(store)
    for unit_id in ("PLS-1", "PLS-3", "PLS-4"):
        refused("unit_ineligible",
            lambda unit_id=unit_id: pools.assemble_pool(f"POOL-{unit_id}", (unit_id,), 200,
                at=ASSEMBLED, actor=ACTOR))
    seed_plasma(store, 5)
    refused("mixed_plasma_class", lambda: pools.assemble_pool("POOL-M", ("PLS-5", "PLS-2"), 400,
        at=ASSEMBLED, actor=ACTOR))
    outcome = _assemble(pools, "POOL-S", ("PLS-2",), 200)
    assert outcome.pool.plasma_class is frac.PlasmaClass.SOURCE
    refused("duplicate_pool", lambda: pools.assemble_pool("POOL-S", ("PLS-5",), 200,
        at=ASSEMBLED, actor=ACTOR))
    refused("pool_not_found", lambda: pools.get_pool("POOL-404"))
    # A pooled unit cannot be pooled again.
    refused("unit_ineligible", lambda: pools.assemble_pool("POOL-R", ("PLS-2",), 200,
        at=ASSEMBLED, actor=ACTOR))


def _pool(store: Store, target: int = 440) -> FractionationStore:
    for n in (1, 2):
        seed_plasma(store, n)
    pools = FractionationStore(store)
    pools.assemble_pool("POOL-1", ("PLS-1", "PLS-2"), target, at=ASSEMBLED, actor=ACTOR)
    return pools


def _assemble(pools: FractionationStore, pool_id: str, units: tuple[str, ...],
              target: int) -> PoolOutcome:
    return pools.assemble_pool(pool_id, units, target, at=ASSEMBLED, actor=ACTOR)


def _ship(pools: FractionationStore, shipment_id: str = "SHIP-1",
          pool_id: str = "POOL-1", *, celsius: Fraction = Fraction(-25),
          at: datetime = HOLD_ENDS) -> ShipmentOutcome:
    return pools.ship_pool(shipment_id, pool_id, "Fractionator Ltd",
                           celsius=celsius, at=at, actor=ACTOR)


def test_shipment_waits_out_the_inventory_hold(store: Store) -> None:
    pools = _pool(store)
    early = _ship(pools, at=HOLD_ENDS - timedelta(seconds=1))
    assert not early.shipped and early.reason_codes == ("inventory_hold",)
    assert early.pool.hold_until == HOLD_ENDS
    assert pools.shipment_for("POOL-1") is None
    assert pools.get_pool("POOL-1").status is frac.PoolStatus.ASSEMBLED
    refused("shipment_too_warm", lambda: _ship(pools, celsius=Fraction("-19.9")))
    shipped = _ship(pools, celsius=Fraction(-20))
    assert shipped.shipped and shipped.shipment is not None
    assert shipped.shipment.volume_ml == 440
    assert shipped.pool.status is frac.PoolStatus.SHIPPED
    assert pools.shipment_for("POOL-1") == shipped.shipment
    refused("pool_not_shippable", lambda: _ship(pools, "SHIP-2"))


def test_yield_recorded_once_per_product_after_shipment(store: Store) -> None:
    pools = _pool(store)
    refused("pool_not_shipped", lambda: pools.record_yield("Y-1", "POOL-1",
        frac.ProductKind.ALBUMIN, Fraction("8.8"),
        at=HOLD_ENDS, actor=ACTOR))
    _ship(pools)
    outcome = pools.record_yield("Y-1", "POOL-1", frac.ProductKind.ALBUMIN,
                                 Fraction("8.8"), at=HOLD_ENDS + timedelta(days=30),
                                 actor=ACTOR)
    assert outcome.record.expected == 11 and outcome.record.recovery == Fraction(4, 5)
    assert outcome.record.standing is frac.YieldStanding.IN_BAND
    low = pools.record_yield("Y-2", "POOL-1", frac.ProductKind.IMMUNOGLOBULIN,
                             Fraction("1.0"), at=HOLD_ENDS + timedelta(days=30),
                             actor=ACTOR)
    assert low.record.standing is frac.YieldStanding.LOW
    assert [record.yield_id for record in pools.yields_for("POOL-1")] == ["Y-1", "Y-2"]
    refused("duplicate_product_yield", lambda: pools.record_yield("Y-3", "POOL-1",
        frac.ProductKind.ALBUMIN, Fraction(9),
        at=HOLD_ENDS + timedelta(days=31), actor=ACTOR))
    refused("negative_yield", lambda: pools.record_yield("Y-4", "POOL-1",
        frac.ProductKind.FIBRINOGEN, Fraction(-1),
        at=HOLD_ENDS + timedelta(days=31), actor=ACTOR))


def test_lookback_quarantines_assembled_and_recalls_shipped(store: Store) -> None:
    pools = _pool(store)
    seed_plasma(store, 3)
    seed_plasma(store, 4)
    _assemble(pools, "POOL-2", ("PLS-3", "PLS-4"), 440)
    _ship(pools, "SHIP-2", "POOL-2")
    outcome = pools.lookback("DON-1", at=ASSEMBLED + timedelta(days=1), actor=ACTOR)
    assert outcome.affected and len(outcome.cases) == 1
    case = outcome.cases[0]
    assert case.pool_status is frac.PoolStatus.QUARANTINED
    assert case.implicated_volume_ml == 220 and case.exposure_fraction == Fraction(1, 2)
    assert pools.get_pool("POOL-1").status is frac.PoolStatus.QUARANTINED
    assert [m.unit_id for m in outcome.exposures[0].exposed] == ["PLS-2"]
    again = pools.lookback("DON-1", at=ASSEMBLED + timedelta(days=2), actor=ACTOR)
    assert again.cases == outcome.cases  # raised once, however often checked
    recalled = pools.lookback("DON-3", at=HOLD_ENDS + timedelta(days=1), actor=ACTOR)
    assert recalled.cases[0].pool_status is frac.PoolStatus.RECALLED
    assert pools.get_pool("POOL-2").status is frac.PoolStatus.RECALLED
    refused("pool_not_shippable", lambda: _ship(pools))
    seed_plasma(store, 9)
    clean = pools.lookback("DON-9", at=ASSEMBLED, actor=ACTOR)
    assert not clean.affected and clean.cases == ()
    refused("donation_not_found", lambda: pools.lookback("DON-404", at=ASSEMBLED, actor=ACTOR))


def test_summary_counts_holds_shortfalls_and_yields(store: Store) -> None:
    pools = _pool(store, target=500)
    seed_plasma(store, 3, donation_type="plasma_apheresis", volume_ml=600)
    _assemble(pools, "POOL-S", ("PLS-3",), 600)
    summary = pools.summary(ASSEMBLED)
    assert (summary.pools, summary.assembled, summary.shipped) == (2, 2, 0)
    assert summary.recovered_volume_ml == 440 and summary.source_volume_ml == 600
    assert summary.held_pools == 2
    assert (summary.shortfall_pools, summary.shortfall_ml) == (1, 60)
    assert summary.needs_attention and summary.lookback_cases == 0
    _ship(pools)
    pools.record_yield("Y-1", "POOL-1", frac.ProductKind.ALBUMIN, Fraction(5),
                       at=HOLD_ENDS + timedelta(days=9), actor=ACTOR)
    later = pools.summary(HOLD_ENDS)
    assert later.shipped == 1 and later.held_pools == 0
    assert (later.yields_recorded, later.yields_out_of_band) == (1, 1)
    assert later.shortfall_pools == 0 and later.needs_attention


def test_malaria_antibody_gates_only_when_performed(store: Store) -> None:
    seed_plasma(store, 1)
    store.execute("INSERT INTO test_results (result_id, donation_id, test_code, stage,"
        " result, performed_at, performed_by)"
        " VALUES ('TR-MAL', 'DON-1', 'malaria_antibody', 'initial', 'reactive',"
        " '2026-12-01T12:00:00+00:00', 'tech-1')")
    refused("unit_ineligible", lambda: FractionationStore(store).assemble_pool("POOL-MAL",
        ("PLS-1",), 220, at=ASSEMBLED, actor=ACTOR))


def test_summary_of_empty_service_needs_no_attention(store: Store) -> None:
    summary = FractionationStore(store).summary(ASSEMBLED)
    assert summary.pools == 0 and summary.recovered_volume_ml == 0
    assert summary.source_volume_ml == 0 and summary.held_pools == 0
    assert summary.lookback_cases == 0 and not summary.needs_attention


def test_shipment_and_yield_ids_are_unique(store: Store) -> None:
    pools = _pool(store)
    seed_plasma(store, 3)
    seed_plasma(store, 4)
    _assemble(pools, "POOL-2", ("PLS-3", "PLS-4"), 440)
    _ship(pools)
    refused("duplicate_shipment", lambda: _ship(pools, pool_id="POOL-2"))
    pools.record_yield("Y-1", "POOL-1", frac.ProductKind.ALBUMIN, Fraction(11),
                       at=HOLD_ENDS + timedelta(days=20), actor=ACTOR)
    refused("duplicate_yield", lambda: pools.record_yield(
        "Y-1", "POOL-1", frac.ProductKind.FIBRINOGEN, Fraction(1),
        at=HOLD_ENDS + timedelta(days=21), actor=ACTOR))
    shipment = pools.shipment_for("POOL-1")
    assert shipment is not None and shipment.fractionator == "Fractionator Ltd"
    assert pools.shipment_for("POOL-2") is None
