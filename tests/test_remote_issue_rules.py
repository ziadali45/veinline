"""Remote fridge excursion, wastage, and allocation rules, exact."""

from __future__ import annotations

from fractions import Fraction

from remote_issue_helpers import make_issue, make_stock
from veinline.blood import BloodGroup
from veinline.remote_issue import allocate_remote, assess_temperature, assess_wastage


def test_temperature_in_band_bounds_included() -> None:
    result = assess_temperature(make_stock(
        min_temperature_celsius=Fraction(2), max_temperature_celsius=Fraction(6),
        current_temperature_celsius=Fraction(6)))
    assert not result.excursion and result.direction == "none"
    assert result.max_deviation_celsius == 0 and not result.quarantine
    assert result.monitoring_completeness == 1 and not result.monitoring_gap
    assert (result.band_low_celsius, result.band_high_celsius) == (2, 6)


def test_short_acknowledged_excursion_alerts_without_quarantine() -> None:
    result = assess_temperature(make_stock(
        max_temperature_celsius=Fraction(13, 2), current_temperature_celsius=Fraction(13, 2),
        minutes_out_of_band=30, longest_excursion_minutes=30))
    assert result.excursion and result.direction == "high"
    assert result.max_deviation_celsius == Fraction(1, 2)
    assert result.current_out_of_band and not result.quarantine
    assert result.reason_codes == ()


def test_excursion_quarantine_reasons_exact() -> None:
    severe = assess_temperature(make_stock(
        min_temperature_celsius=Fraction(1, 2), max_temperature_celsius=Fraction(21, 2),
        minutes_out_of_band=31, longest_excursion_minutes=20,
        alarm_acknowledged=False, readings_recorded=45))
    assert severe.direction == "both"
    assert severe.max_deviation_celsius == Fraction(9, 2)
    assert severe.reason_codes == ("temperature_severe_low", "temperature_severe_high",
                                   "excursion_duration_exceeded",
                                   "excursion_unacknowledged", "monitoring_incomplete")
    assert severe.quarantine
    assert severe.monitoring_completeness == Fraction(15, 16)
    assert severe.monitoring_gap
    # Boundaries: exactly 1 C / 10 C / 30 minutes / 19-20 completeness pass.
    edge = assess_temperature(make_stock(
        min_temperature_celsius=Fraction(1), max_temperature_celsius=Fraction(10),
        minutes_out_of_band=30, longest_excursion_minutes=30,
        readings_expected=20, readings_recorded=19))
    assert edge.reason_codes == () and edge.monitoring_gap
    low = assess_temperature(make_stock(
        min_temperature_celsius=Fraction(3, 2), minutes_out_of_band=5,
        longest_excursion_minutes=5))
    assert low.direction == "low" and low.max_deviation_celsius == Fraction(1, 2)


def test_wastage_exact_shares_and_threshold() -> None:
    result = assess_wastage(make_stock())
    assert result.wasted == 4 and result.wastage_rate == Fraction(1, 25)
    assert result.expired_share == Fraction(1, 2)
    assert result.temperature_share == Fraction(1, 4)
    assert result.damaged_share == Fraction(1, 4)
    assert not result.above_threshold
    # Exactly one in twenty is not above; one more unit is.
    edge = assess_wastage(make_stock(expired_wasted=3))
    assert edge.wastage_rate == Fraction(1, 20) and not edge.above_threshold
    over = assess_wastage(make_stock(expired_wasted=4))
    assert over.wastage_rate == Fraction(3, 50) and over.above_threshold
    none = assess_wastage(make_stock(units_received=0, expired_wasted=0,
                                     temperature_wasted=0, damaged_wasted=0))
    assert none.wastage_rate is None and none.expired_share is None
    assert not none.above_threshold


def _lines(stock_overrides: dict[str, object],
           issue_overrides: dict[str, object]) -> list[tuple[BloodGroup, int]]:
    result = allocate_remote(make_stock(**stock_overrides), make_issue(**issue_overrides))
    return [(line.group, line.units) for line in result.lines]


def test_allocation_exact_group_first() -> None:
    result = allocate_remote(make_stock(), make_issue())
    assert [(line.group, line.units) for line in result.lines] == [(BloodGroup.A_POS, 2)]
    assert result.complete and result.exact_units == 2 and result.substitute_units == 0
    assert result.o_neg_units == 0 and result.o_neg_reserved_units == 4


def test_allocation_substitutes_rh_matched_before_negative_o_neg_held() -> None:
    # A+ patient, 8 units: A+ 6, then O+ before A-, O- held back.
    lines = _lines({}, {"units_requested": 8})
    assert lines == [(BloodGroup.A_POS, 6), (BloodGroup.O_POS, 2)]
    lines = _lines({"o_pos_on_hand": 0}, {"units_requested": 8})
    assert lines == [(BloodGroup.A_POS, 6), (BloodGroup.A_NEG, 2)]
    short = allocate_remote(make_stock(o_pos_on_hand=0, a_neg_on_hand=0),
                            make_issue(units_requested=8))
    assert short.allocated == 6 and short.shortfall == 2 and not short.complete
    assert short.o_neg_reserved_units == 4 and short.o_neg_units == 0
    override = allocate_remote(make_stock(o_pos_on_hand=0, a_neg_on_hand=0),
                               make_issue(units_requested=8, emergency_override=True))
    assert [(line.group, line.units) for line in override.lines] == [
        (BloodGroup.A_POS, 6), (BloodGroup.O_NEG, 2)]
    assert override.complete and override.o_neg_units == 2
    assert override.o_neg_reserved_units == 0


def test_allocation_rh_negative_and_unstocked_groups() -> None:
    # A- patient may take O- without override; O+ is incompatible.
    lines = _lines({}, {"patient_group": BloodGroup.A_NEG, "units_requested": 4})
    assert lines == [(BloodGroup.A_NEG, 2), (BloodGroup.O_NEG, 2)]
    # B+ patient: only O+ stocked substitute, O- held without override.
    lines = _lines({}, {"patient_group": BloodGroup.B_POS, "units_requested": 3})
    assert lines == [(BloodGroup.O_POS, 3)]
    # B- patient: O- only.
    lines = _lines({}, {"patient_group": BloodGroup.B_NEG, "units_requested": 3})
    assert lines == [(BloodGroup.O_NEG, 3)]
    # AB+ patient: A+ exact-tier substitute first by stocked order rules.
    lines = _lines({}, {"patient_group": BloodGroup.AB_POS, "units_requested": 7})
    assert lines == [(BloodGroup.A_POS, 6), (BloodGroup.O_POS, 1)]
    # O- patient: exact only, never Rh-positive stock.
    result = allocate_remote(make_stock(), make_issue(
        patient_group=BloodGroup.O_NEG, units_requested=6))
    assert result.allocated == 4 and result.shortfall == 2
    assert result.o_neg_units == 4 and result.exact_units == 4
