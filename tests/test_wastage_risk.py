"""Expiry-risk forecast: FEFO prefixes against exact daily demand."""

from datetime import timedelta
from fractions import Fraction

from conftest import NOW as AT
from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.wastage import ExpiringUnit, ExpiryRiskBand, ExpiryRiskCell, expiry_risk

PLATELETS_ONEG = (ComponentType.PLATELETS, BloodGroup.O_NEG)


def unit(unit_id: str, *, days: float,
         component: ComponentType = ComponentType.PLATELETS,
         group: BloodGroup = BloodGroup.O_NEG) -> ExpiringUnit:
    return ExpiringUnit(unit_id, component, group, AT + timedelta(days=days))


def test_demand_absorbs_expiring_stock_no_risk() -> None:
    units = [unit("U-1", days=1), unit("U-2", days=2), unit("U-3", days=3)]
    cells = expiry_risk(units, daily_demand={PLATELETS_ONEG: Fraction(2)},
                        at=AT, horizon_days=7)
    assert len(cells) == 1
    cell = cells[0]
    assert cell.expiring_units == 3 and cell.already_expired == 0
    assert cell.expected_demand == Fraction(14)
    assert cell.expected_waste == 0 and cell.at_risk_units == 0
    assert cell.band is ExpiryRiskBand.NONE and not cell.flagged
    assert cell.unit_ids == ("U-1", "U-2", "U-3")  # FEFO order kept
    assert cell.earliest_expiry == AT + timedelta(days=1)


def test_shortfall_is_exact_fraction_not_rounded() -> None:
    # Three units expire in two days; demand 5/4 a day reaches 5/2
    # of them, so half a unit of waste is expected, one at risk.
    units = [unit("U-1", days=2), unit("U-2", days=2), unit("U-3", days=2)]
    cell = expiry_risk(units, daily_demand={PLATELETS_ONEG: Fraction(5, 4)},
                       at=AT, horizon_days=7)[0]
    assert cell.expected_waste == Fraction(1, 2)
    assert cell.at_risk_units == 1
    assert cell.waste_share == Fraction(1, 6)
    assert cell.band is ExpiryRiskBand.WATCH and cell.flagged


def test_staggered_expiry_uses_each_units_own_deadline() -> None:
    # One unit tomorrow, three more on day 2, demand 1/day: by day 2
    # demand reaches 2 of 4, so 2 wasted even though horizon demand
    # over 7 days (7) exceeds the expiring count.
    units = [unit("U-1", days=1), unit("U-2", days=2), unit("U-3", days=2),
             unit("U-4", days=2)]
    cell = expiry_risk(units, daily_demand={PLATELETS_ONEG: Fraction(1)},
                       at=AT, horizon_days=7)[0]
    assert cell.expected_demand == Fraction(7)
    assert cell.expected_waste == Fraction(2)
    assert cell.at_risk_units == 2
    assert cell.band is ExpiryRiskBand.HIGH  # share 1/2 over the 1/4 line


def test_already_expired_on_shelf_is_certain_high_risk() -> None:
    units = [unit("U-OLD", days=-1), unit("U-1", days=3)]
    cell = expiry_risk(units, daily_demand={PLATELETS_ONEG: Fraction(5)},
                       at=AT, horizon_days=7)[0]
    assert cell.already_expired == 1
    assert cell.expected_waste == Fraction(1)
    assert cell.band is ExpiryRiskBand.HIGH


def test_zero_demand_wastes_everything_expiring() -> None:
    units = [unit("U-1", days=1), unit("U-2", days=1)]
    cell = expiry_risk(units, daily_demand={}, at=AT, horizon_days=3)[0]
    assert cell.daily_demand == 0 and cell.expected_waste == Fraction(2)
    assert cell.at_risk_units == 2 and cell.waste_share == Fraction(1)


def test_horizon_excludes_later_expiry_and_cells_sort_flagged_first() -> None:
    units = [unit("U-LATE", days=30),
             unit("U-RBC", days=2, component=ComponentType.RED_CELLS),
             unit("U-PLT", days=2)]
    demand = {PLATELETS_ONEG: Fraction(0),
              (ComponentType.RED_CELLS, BloodGroup.O_NEG): Fraction(10)}
    cells = expiry_risk(units, daily_demand=demand, at=AT, horizon_days=7)
    assert [cell.component_type for cell in cells] == [
        ComponentType.PLATELETS, ComponentType.RED_CELLS]
    assert cells[0].flagged and not cells[1].flagged
    assert all("U-LATE" not in cell.unit_ids for cell in cells)


def test_no_expiring_units_no_cells_and_bad_inputs_refused() -> None:
    assert expiry_risk([], daily_demand={}, at=AT, horizon_days=7) == ()
    refused("horizon_days_out_of_range",
            lambda: expiry_risk([], daily_demand={}, at=AT, horizon_days=0))
    refused("bad_daily_demand",
            lambda: expiry_risk([unit("U-1", days=1)],
                                daily_demand={PLATELETS_ONEG: Fraction(-1)},
                                at=AT, horizon_days=7))


def test_empty_cell_waste_share_is_none_not_zero() -> None:
    cell = ExpiryRiskCell(ComponentType.PLASMA, BloodGroup.AB_POS, 0, 0, Fraction(1),
                          Fraction(7), Fraction(0), 0, None, ())
    assert cell.waste_share is None and cell.band is ExpiryRiskBand.NONE
