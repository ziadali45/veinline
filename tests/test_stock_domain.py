"""Stock maths: FEFO order, expiry horizons, shortage assessment."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import NOW
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus
from veinline.placement import StockUnit
from veinline.stock import ExpiryHorizon, assess_stock, expiry_horizon, fefo_key

C = ComponentType
S = ComponentStatus


@pytest.mark.parametrize(
    ("offset", "horizon"),
    [
        (timedelta(seconds=-1), ExpiryHorizon.EXPIRED),
        (timedelta(0), ExpiryHorizon.EXPIRED),
        (timedelta(hours=1), ExpiryHorizon.WITHIN_24H),
        (timedelta(hours=24), ExpiryHorizon.WITHIN_24H),
        (timedelta(hours=24, seconds=1), ExpiryHorizon.WITHIN_72H),
        (timedelta(hours=72), ExpiryHorizon.WITHIN_72H),
        (timedelta(days=7), ExpiryHorizon.WITHIN_7D),
        (timedelta(days=7, seconds=1), ExpiryHorizon.LATER),
        (timedelta(days=300), ExpiryHorizon.LATER),
    ],
)
def test_expiry_horizon_buckets(offset: timedelta, horizon: ExpiryHorizon) -> None:
    assert expiry_horizon(NOW + offset, now=NOW) is horizon


def test_fefo_key_orders_by_expiry_then_unit_id() -> None:
    def unit(unit_id: str, days: int) -> StockUnit:
        return StockUnit(
            unit_id=unit_id,
            component_type=C.RED_CELLS,
            blood_group=BloodGroup.O_NEG,
            status=S.AVAILABLE,
            volume_ml=280,
            expires_at=NOW + timedelta(days=days),
            location_id=None,
        )

    ordered = sorted([unit("U-2", 5), unit("U-1", 5), unit("U-3", 1)], key=fefo_key)
    assert [item.unit_id for item in ordered] == ["U-3", "U-1", "U-2"]


def test_assess_stock_shortage_surplus_and_status() -> None:
    targets = {
        (C.RED_CELLS, BloodGroup.O_NEG): 10,
        (C.RED_CELLS, BloodGroup.A_POS): 4,
        (C.PLASMA, BloodGroup.AB_POS): 2,
    }
    available = {
        (C.RED_CELLS, BloodGroup.O_NEG): 7,
        (C.RED_CELLS, BloodGroup.A_POS): 9,
        (C.PLATELETS, BloodGroup.O_NEG): 99,
    }
    assessment = assess_stock(available, targets)
    assert assessment.has_shortage
    assert assessment.status == "shortage"
    assert assessment.total_shortage == 5  # 3 red cells O- + 2 plasma AB+
    assert assessment.total_surplus == 5
    by_cell = {(c.component_type, c.blood_group): c for c in assessment.cells}
    assert by_cell[(C.RED_CELLS, BloodGroup.O_NEG)].shortage == 3
    assert by_cell[(C.PLASMA, BloodGroup.AB_POS)].available == 0
    # Untargeted platelet stock is unmanaged, not assessed.
    assert (C.PLATELETS, BloodGroup.O_NEG) not in by_cell


def test_assess_stock_balanced_and_surplus() -> None:
    targets = {(C.RED_CELLS, BloodGroup.B_NEG): 3}
    exact = assess_stock({(C.RED_CELLS, BloodGroup.B_NEG): 3}, targets)
    assert exact.status == "balanced"
    assert not exact.has_shortage
    over = assess_stock({(C.RED_CELLS, BloodGroup.B_NEG): 8}, targets)
    assert over.status == "surplus"
    assert over.total_surplus == 5
    empty = assess_stock({}, {})
    assert empty.cells == ()
    assert empty.status == "balanced"
