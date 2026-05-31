"""Electronic crossmatch eligibility and replenishment, exact."""

from __future__ import annotations

from fractions import Fraction

from remote_issue_helpers import make_issue, make_stock
from veinline.blood import BloodGroup, ComponentType
from veinline.remote_issue import ReplenishmentUrgency, assess_remote_issue


def test_eligible_issue_and_routine_replenishment_exact() -> None:
    result = assess_remote_issue(make_stock(), make_issue())
    assert result.eligible and result.reason_codes == () and not result.alert
    replenishment = result.replenishment
    # A+ 6 -> 4 after issuing 2: order 2 back to par, routine 24h.
    assert [(line.group, line.remaining, line.order_units)
            for line in replenishment.lines] == [
        (BloodGroup.O_NEG, 4, 0), (BloodGroup.O_POS, 6, 0),
        (BloodGroup.A_NEG, 2, 0), (BloodGroup.A_POS, 4, 2)]
    assert replenishment.total_remaining == 16
    assert replenishment.total_order_units == 2
    assert replenishment.fill_rate_after == Fraction(8, 9)
    assert replenishment.days_of_cover_before == Fraction(12)
    assert replenishment.days_of_cover_after == Fraction(32, 3)
    assert replenishment.urgency is ReplenishmentUrgency.ROUTINE
    assert replenishment.urgency.due_within_hours == 24
    assert replenishment.reason_codes == ("below_par_after_issue",)


def test_no_replenishment_when_surplus_covers_issue() -> None:
    result = assess_remote_issue(make_stock(a_pos_on_hand=8), make_issue())
    assert result.replenishment.urgency is ReplenishmentUrgency.NONE
    assert result.replenishment.urgency.due_within_hours is None
    assert result.replenishment.total_order_units == 0
    assert result.replenishment.reason_codes == ()


def test_urgent_replenishment_triggers() -> None:
    # Issuing the last O- units: urgent, order back to par.
    emptied = assess_remote_issue(make_stock(), make_issue(
        patient_group=BloodGroup.O_NEG, units_requested=4))
    assert emptied.replenishment.urgency is ReplenishmentUrgency.URGENT
    assert emptied.replenishment.urgency.due_within_hours == 4
    assert "o_neg_empty_after_issue" in emptied.replenishment.reason_codes
    assert emptied.replenishment.lines[0].order_units == 4
    # Quarantine is urgent even at par.
    quarantined = assess_remote_issue(make_stock(
        max_temperature_celsius=Fraction(11), minutes_out_of_band=10,
        longest_excursion_minutes=10), make_issue())
    assert quarantined.replenishment.urgency is ReplenishmentUrgency.URGENT
    assert "temperature_quarantine" in quarantined.replenishment.reason_codes
    # Expiry risk: more than a quarter of remaining expiring in 48h.
    expiry = assess_remote_issue(make_stock(expiring_within_48h=5), make_issue())
    assert "expiry_risk" in expiry.replenishment.reason_codes
    edge = assess_remote_issue(make_stock(expiring_within_48h=4), make_issue())
    assert "expiry_risk" not in edge.replenishment.reason_codes  # 4/16 is a quarter
    # Wastage and monitoring triggers are routine on their own.
    wasteful = assess_remote_issue(make_stock(expired_wasted=4, a_pos_on_hand=8),
                                   make_issue())
    assert wasteful.replenishment.reason_codes == ("wastage_above_threshold",)
    gap = assess_remote_issue(make_stock(readings_recorded=47, a_pos_on_hand=8),
                              make_issue())
    assert gap.replenishment.reason_codes == ("monitoring_gap",)
    assert gap.eligible  # 47/48 completeness does not quarantine


def test_electronic_eligibility_each_refusal() -> None:
    cases = [
        ({"antibody_screen_negative": False}, "antibody_screen_not_negative"),
        ({"patient_group_confirmed": False}, "patient_group_unconfirmed"),
        ({"historical_antibody": True}, "historical_antibody_present"),
        ({"sample_age_minutes": 4320}, "sample_expired"),
        ({"shortest_unit_expiry_hours": 0}, "unit_expired"),
        ({"units_requested": 20}, "insufficient_compatible_stock"),
    ]
    for overrides, code in cases:
        result = assess_remote_issue(make_stock(), make_issue(**overrides))
        assert not result.eligible and code in result.reason_codes, overrides
        assert result.alert
    # Sample one minute inside the 72-hour window is eligible.
    fresh = assess_remote_issue(make_stock(), make_issue(sample_age_minutes=4319))
    assert fresh.eligible


def test_override_lifts_only_o_neg_preservation() -> None:
    stock = make_stock(o_pos_on_hand=0, a_neg_on_hand=0)
    held = assess_remote_issue(stock, make_issue(units_requested=8))
    assert held.reason_codes == ("insufficient_compatible_stock", "o_neg_preserved")
    override = assess_remote_issue(stock, make_issue(units_requested=8,
                                                     emergency_override=True))
    assert override.eligible
    # Override never lifts a positive screen or quarantine.
    screened = assess_remote_issue(stock, make_issue(
        units_requested=8, emergency_override=True, antibody_screen_negative=False))
    assert screened.reason_codes == ("antibody_screen_not_negative",)
    quarantined = assess_remote_issue(
        make_stock(max_temperature_celsius=Fraction(11), minutes_out_of_band=5,
                   longest_excursion_minutes=5),
        make_issue(emergency_override=True))
    assert quarantined.reason_codes == ("temperature_quarantine",)
    plasma = assess_remote_issue(make_stock(component_type=ComponentType.PLASMA),
                                 make_issue())
    assert "remote_component_unsupported" in plasma.reason_codes


def test_below_par_and_excursion_alert_even_when_eligible() -> None:
    below = assess_remote_issue(make_stock(a_pos_on_hand=5), make_issue())
    assert below.eligible and below.alert and below.par.below_par
    excursion = assess_remote_issue(make_stock(
        max_temperature_celsius=Fraction(13, 2), minutes_out_of_band=10,
        longest_excursion_minutes=10), make_issue())
    assert excursion.eligible and excursion.alert
    assert excursion.temperature.excursion and not excursion.temperature.quarantine
