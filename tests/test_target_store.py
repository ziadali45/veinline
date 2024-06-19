"""Repository: stock targets and shortage reporting."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, raises_code
from inventory_helpers import seed_unit_via_sql as seed
from veinline.blood import BloodGroup, ComponentType
from veinline.store import Store
from veinline.target_store import TargetStore


def test_targets_upsert_list_and_validation(store: Store) -> None:
    targets = TargetStore(store)
    targets.set_target(ComponentType.RED_CELLS, BloodGroup.O_NEG, 10, actor=ACTOR)
    targets.set_target(ComponentType.PLASMA, BloodGroup.AB_POS, 2, actor=ACTOR)
    updated = targets.set_target(ComponentType.RED_CELLS, BloodGroup.O_NEG, 12, actor="lead-1")
    assert updated.target_units == 12
    listed = targets.list_targets()
    assert [(t.component_type, t.blood_group, t.target_units) for t in listed] == [
        (ComponentType.PLASMA, BloodGroup.AB_POS, 2),
        (ComponentType.RED_CELLS, BloodGroup.O_NEG, 12),
    ]
    audit = store.audit_trail("stock_target", "red_cells:O-")
    assert [row["detail"] for row in audit] == ["target 10", "target 12"]
    with raises_code("target_units_out_of_range"):
        targets.set_target(ComponentType.RED_CELLS, BloodGroup.O_NEG, -1, actor=ACTOR)


def test_shortage_report_joins_targets_with_issuable_counts(store: Store) -> None:
    shortages = TargetStore(store)
    with raises_code("no_stock_targets"):
        shortages.shortage_report(now=NOW)
    shortages.set_target(ComponentType.RED_CELLS, BloodGroup.O_NEG, 3, actor=ACTOR)
    shortages.set_target(ComponentType.RED_CELLS, BloodGroup.A_POS, 1, actor=ACTOR)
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
