"""Repository: stock summary, FEFO, expiring window, expiry sweep."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, raises_code
from inventory_helpers import fridge, place
from inventory_helpers import seed_unit_via_sql as seed
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.placement_store import PlacementStore
from veinline.stock_store import StockStore
from veinline.store import Store


def test_stock_summary_zero_filled_grid_exact_counts(store: Store) -> None:
    summary = StockStore(store)
    seed(store, "S-1")
    seed(store, "S-2")
    seed(store, "S-3", blood_group=BloodGroup.A_POS)
    seed(store, "S-4", status=ComponentStatus.QUARANTINED)
    seed(store, "S-5", expires_at=NOW - timedelta(hours=1))
    seed(
        store,
        "S-6",
        component_type=ComponentType.PLASMA,
        blood_group=BloodGroup.AB_POS,
        status=ComponentStatus.QUARANTINED,
        expires_at=NOW - timedelta(days=1),
    )
    seed(store, "S-7", status=ComponentStatus.DISCARDED)
    cells = summary.stock_summary(now=NOW)
    assert len(cells) == len(ComponentType) * len(BloodGroup)
    by_cell = {(c.component_type, c.blood_group): c for c in cells}
    red_o_neg = by_cell[(ComponentType.RED_CELLS, BloodGroup.O_NEG)]
    assert (red_o_neg.available, red_o_neg.quarantined) == (2, 1)
    assert red_o_neg.expired_awaiting_sweep == 1
    plasma = by_cell[(ComponentType.PLASMA, BloodGroup.AB_POS)]
    assert (plasma.available, plasma.quarantined, plasma.expired_awaiting_sweep) == (0, 0, 1)
    empty = by_cell[(ComponentType.PLATELETS, BloodGroup.B_NEG)]
    assert (empty.available, empty.quarantined, empty.expired_awaiting_sweep) == (0, 0, 0)
    assert sum(cell.available for cell in cells) == 3


def test_fefo_order_compatibility_and_clock_expiry(store: Store) -> None:
    fefo = StockStore(store)
    seed(store, "F-LATE", expires_at=NOW + timedelta(days=9))
    seed(store, "F-EARLY", expires_at=NOW + timedelta(days=2))
    seed(store, "F-APOS", blood_group=BloodGroup.A_POS, expires_at=NOW + timedelta(days=1))
    seed(store, "F-STALE", expires_at=NOW - timedelta(minutes=5))
    seed(store, "F-HELD", status=ComponentStatus.QUARANTINED, expires_at=NOW + timedelta(hours=3))
    seed(
        store, "F-PLASMA", component_type=ComponentType.PLASMA, expires_at=NOW + timedelta(hours=2)
    )
    all_red = fefo.fefo_list(ComponentType.RED_CELLS, now=NOW)
    assert [unit.unit_id for unit in all_red] == ["F-APOS", "F-EARLY", "F-LATE"]
    # A+ recipient: O-, O+, A-, A+ donor red cells are compatible.
    for_a_pos = fefo.fefo_list(ComponentType.RED_CELLS, recipient_group=BloodGroup.A_POS, now=NOW)
    assert [unit.unit_id for unit in for_a_pos] == ["F-APOS", "F-EARLY", "F-LATE"]
    # O- recipient: only O- donor units.
    for_o_neg = fefo.fefo_list(ComponentType.RED_CELLS, recipient_group=BloodGroup.O_NEG, now=NOW)
    assert [unit.unit_id for unit in for_o_neg] == ["F-EARLY", "F-LATE"]
    limited = fefo.fefo_list(ComponentType.RED_CELLS, now=NOW, limit=2)
    assert [unit.unit_id for unit in limited] == ["F-APOS", "F-EARLY"]
    assert fefo.fefo_list(ComponentType.PLATELETS, now=NOW) == ()


def test_fefo_plasma_compatibility_is_reversed(store: Store) -> None:
    plasma_stock = StockStore(store)
    seed(store, "P-AB", component_type=ComponentType.PLASMA, blood_group=BloodGroup.AB_NEG)
    seed(store, "P-O", component_type=ComponentType.PLASMA, blood_group=BloodGroup.O_POS)
    # O recipient can take any plasma; AB recipient only AB plasma.
    for_o = plasma_stock.fefo_list(ComponentType.PLASMA, recipient_group=BloodGroup.O_NEG, now=NOW)
    assert {unit.unit_id for unit in for_o} == {"P-AB", "P-O"}
    for_ab = plasma_stock.fefo_list(
        ComponentType.PLASMA, recipient_group=BloodGroup.AB_POS, now=NOW
    )
    assert [unit.unit_id for unit in for_ab] == ["P-AB"]


def test_expiring_within_window_boundaries(store: Store) -> None:
    expiry = StockStore(store)
    seed(store, "E-SOON", expires_at=NOW + timedelta(hours=12))
    seed(store, "E-EDGE", expires_at=NOW + timedelta(hours=24))
    seed(store, "E-FAR", expires_at=NOW + timedelta(hours=25))
    seed(store, "E-GONE", expires_at=NOW)
    seed(store, "E-HELD", status=ComponentStatus.QUARANTINED, expires_at=NOW + timedelta(hours=6))
    found = expiry.expiring_within(hours=24, now=NOW)
    assert [unit.unit_id for unit in found] == ["E-HELD", "E-SOON", "E-EDGE"]
    with raises_code("hours_out_of_range"):
        expiry.expiring_within(hours=0, now=NOW)


def test_expired_sweep_semantics_and_idempotence(store: Store) -> None:
    sweeper = StockStore(store)
    inventory = PlacementStore(store)
    fridge(store, "FRIDGE-SW")
    seed(store, "SW-OLD", expires_at=NOW - timedelta(hours=2))
    seed(store, "SW-HELD", status=ComponentStatus.QUARANTINED, expires_at=NOW - timedelta(hours=5))
    seed(store, "SW-FRESH", expires_at=NOW + timedelta(days=3))
    seed(store, "SW-DISC", status=ComponentStatus.DISCARDED, expires_at=NOW - timedelta(days=1))
    place(store, "SW-OLD", "FRIDGE-SW")
    assert sweeper.expired_sweep(actor=ACTOR, now=NOW) == ("SW-HELD", "SW-OLD")  # FEFO order
    assert inventory.get_unit("SW-OLD").status is ComponentStatus.EXPIRED
    # Location kept, no movement row: nothing physically moved.
    assert inventory.get_unit("SW-OLD").location_id == "FRIDGE-SW"
    assert len(inventory.unit_location_history("SW-OLD")) == 1
    assert inventory.get_unit("SW-FRESH").status is ComponentStatus.AVAILABLE
    assert inventory.get_unit("SW-DISC").status is ComponentStatus.DISCARDED
    audit = store.audit_trail("component_unit", "SW-OLD")
    assert [row["action"] for row in audit] == ["inventory.place", "inventory.expire"]
    assert sweeper.expired_sweep(actor=ACTOR, now=NOW) == ()
    with raises_code("blank_actor"):
        sweeper.expired_sweep(actor=" ", now=NOW)


def test_unit_status_counts_zero_filled(store: Store) -> None:
    counter = StockStore(store)
    seed(store, "CT-1")
    seed(store, "CT-2", status=ComponentStatus.SPLIT)
    counts = counter.unit_status_counts()
    assert counts[ComponentStatus.AVAILABLE] == 1
    assert counts[ComponentStatus.SPLIT] == 1
    assert counts[ComponentStatus.POOLED] == 0
    assert set(counts) == set(ComponentStatus)
