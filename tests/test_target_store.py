"""Repository: stock targets and shortage reporting."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from inventory_helpers import seed_stock_unit as seed
from veinline.blood import BloodGroup, ComponentType
from veinline.store import Store
from veinline.target_store import StockTarget, TargetStore


def set_target(store: Store, component: ComponentType, group: BloodGroup, units: int,
               actor: str = ACTOR) -> StockTarget:
    return TargetStore(store).set_target(component, group, units, actor=actor)


def test_targets_upsert_list_and_validation(store: Store) -> None:
    set_target(store, ComponentType.RED_CELLS, BloodGroup.O_NEG, 10)
    set_target(store, ComponentType.PLASMA, BloodGroup.AB_POS, 2)
    updated = set_target(store, ComponentType.RED_CELLS, BloodGroup.O_NEG, 12, actor="lead-1")
    assert updated.target_units == 12
    listed = TargetStore(store).list_targets()
    rows = [(t.component_type, t.blood_group, t.target_units) for t in listed]
    assert rows == [(ComponentType.PLASMA, BloodGroup.AB_POS, 2),
                    (ComponentType.RED_CELLS, BloodGroup.O_NEG, 12)]
    audit = store.audit_trail("stock_target", "red_cells:O-")
    assert [row["detail"] for row in audit] == ["target 10", "target 12"]
    refused("target_units_out_of_range",
            lambda: set_target(store, ComponentType.RED_CELLS, BloodGroup.O_NEG, -1))


def test_shortage_report_joins_targets_with_issuable_counts(store: Store) -> None:
    shortages = TargetStore(store)
    refused("no_stock_targets", lambda: shortages.shortage_report(now=NOW))
    set_target(store, ComponentType.RED_CELLS, BloodGroup.O_NEG, 3)
    set_target(store, ComponentType.RED_CELLS, BloodGroup.A_POS, 1)
    seed(store, "SH-1")
    seed(store, "SH-2", expires_at=NOW - timedelta(hours=1))
    seed(store, "SH-3", blood_group=BloodGroup.A_POS)
    seed(store, "SH-4", blood_group=BloodGroup.A_POS)
    report = shortages.shortage_report(now=NOW)
    # SH-2 is past expiry by the clock, so O- issuable is 1, shortage 2.
    assert report.has_shortage
    assert (report.total_shortage, report.total_surplus) == (2, 1)
    by_group = {cell.blood_group: cell for cell in report.cells}
    assert by_group[BloodGroup.O_NEG].available == 1
    assert by_group[BloodGroup.A_POS].surplus == 1
