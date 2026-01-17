"""Domain: SLA definition validation, windows, credits, months."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import ACTOR, refused
from sla_helpers import make_definition
from veinline.orders import Urgency
from veinline.sla import (
    OrderPerformance,
    PerformanceAssessment,
    SlaStatus,
    assess_at_risk,
    assess_performance,
    build_scorecard,
    credit_breakdown,
    credit_for,
    measurement_from_assessment,
    month_bounds,
    parse_month,
    previous_month_bounds,
    scorecard_entry,
    urgency_measurements,
    validate_definition,
    validate_order_performance,
)


def test_definition_windows_deadline_and_coverage() -> None:
    definition = validate_definition(make_definition())
    assert definition.delivery_minutes(Urgency.EMERGENCY) == 240
    assert definition.delivery_minutes(Urgency.URGENT) == 1440
    assert definition.delivery_minutes(Urgency.ROUTINE) == 4320
    placed = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    assert definition.deadline(Urgency.EMERGENCY, placed) == datetime(
        2026, 12, 1, 13, 0, tzinfo=timezone.utc)
    assert definition.covers(date(2026, 12, 31)) and not definition.covers(date(2027, 1, 1))
    assert definition.covers_period(date(2026, 12, 1), date(2026, 12, 31))
    assert definition.overlaps(date(2026, 12, 31), None)
    assert not definition.overlaps(date(2027, 1, 1), None)
    open_ended = replace(definition, effective_to=None)
    assert open_ended.covers(date(2030, 1, 1)) and open_ended.overlaps(date(2030, 1, 1),
                                                                        date(2030, 1, 2))


def test_definition_refusals() -> None:
    base = make_definition()
    refused("sla_end_before_start", lambda: validate_definition(
        replace(base, effective_to=date(2026, 11, 30))))
    refused("sla_windows_out_of_order", lambda: validate_definition(
        replace(base, urgent_minutes=100)))
    refused("emergency_minutes_out_of_range", lambda: validate_definition(
        replace(base, emergency_minutes=10)))
    refused("invalid_routine_minutes", lambda: validate_definition(
        replace(base, routine_minutes=True)))  # type: ignore[arg-type]
    refused("fill_rate_target_out_of_range", lambda: validate_definition(
        replace(base, fill_rate_target=Fraction(0))))
    refused("invalid_on_time_target", lambda: validate_definition(
        replace(base, on_time_target=0.95)))  # type: ignore[arg-type]
    refused("invalid_monthly_fee_minor", lambda: validate_definition(
        replace(base, monthly_fee_minor=10.5)))  # type: ignore[arg-type]
    refused("credit_cap_percent_out_of_range", lambda: validate_definition(
        replace(base, credit_cap_percent=101)))


def test_credit_schedule_exact_and_capped() -> None:
    definition = DEFINITION
    assert credit_for(definition, ()) == 0
    assert credit_for(definition, ("fill_rate_breach",)) == 5000
    assert credit_for(definition, ("fill_rate_breach", "on_time_breach",
                                   "emergency_delivery_breach")) == 20000
    capped = replace(definition, credit_cap_percent=12)
    assert credit_for(capped, ("fill_rate_breach", "on_time_breach",
                               "emergency_delivery_breach")) == 12000
    odd_fee = replace(definition, monthly_fee_minor=999)
    assert credit_for(odd_fee, ("fill_rate_breach",)) == 50  # 49.95 half up


def test_month_bounds_and_parse() -> None:
    assert month_bounds(2026, 12) == (date(2026, 12, 1), date(2026, 12, 31))
    assert month_bounds(2028, 2) == (date(2028, 2, 1), date(2028, 2, 29))
    assert parse_month("2026-12") == (date(2026, 12, 1), date(2026, 12, 31))
    refused("bad_month", lambda: parse_month("2026-13"))
    refused("bad_month", lambda: parse_month("Dec 2026"))
    refused("month_out_of_range", lambda: month_bounds(2026, 13))


DEC10_0900 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
DEFINITION = make_definition()


def _order(order_id: str, urgency: Urgency, placed: datetime,
           units: tuple[int, int], completed: datetime | None) -> OrderPerformance:
    return OrderPerformance(completed, order_id=order_id, urgency=urgency,
                            placed_at=placed, required_units=units[0],
                            issued_units=units[1])


def _assess_december(orders: tuple[OrderPerformance, ...]) -> PerformanceAssessment:
    return assess_performance(make_definition(), date(2026, 12, 1),
                              date(2026, 12, 31), orders)


def test_assessment_compliant_exact_rates() -> None:
    orders = (
        _order("O-1", Urgency.EMERGENCY, DEC10_0900, (2, 2),
               datetime(2026, 12, 10, 12, 30, tzinfo=timezone.utc)),
        _order("O-2", Urgency.ROUTINE, DEC10_0900, (4, 4),
               datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)),
    )
    result = _assess_december(orders)
    assert result.status is SlaStatus.COMPLIANT and result.breach_codes == ()
    assert result.fill_rate == Fraction(1) and result.on_time_rate == Fraction(1)
    assert result.credit_minor == 0 and result.fill_shortfall == Fraction(0)
    emergency = next(part for part in result.by_urgency
                     if part.urgency is Urgency.EMERGENCY)
    assert emergency.mean_delivery_minutes == Fraction(210)
    assert emergency.worst_delivery_minutes == Fraction(210)


def test_assessment_breaches_pending_and_credit() -> None:
    orders = (
        # Emergency completed one minute past its 240-minute window.
        _order("O-1", Urgency.EMERGENCY, DEC10_0900, (2, 2),
               datetime(2026, 12, 10, 13, 1, tzinfo=timezone.utc)),
        # Urgent half-filled and long past deadline at period end.
        _order("O-2", Urgency.URGENT, DEC10_0900, (4, 2), None),
        # Routine placed on the last day, still inside its window.
        _order("O-3", Urgency.ROUTINE,
               datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc), (2, 0), None),
    )
    result = _assess_december(orders)
    assert result.status is SlaStatus.BREACHED and result.breached
    assert result.breach_codes == ("fill_rate_breach", "on_time_breach",
                                   "emergency_delivery_breach")
    assert result.fill_rate == Fraction(1, 2) and result.on_time_rate == Fraction(0)
    assert result.pending_orders == 1 and result.late_orders == 2
    assert result.fill_shortfall == Fraction(9, 20)
    assert result.credit_minor == 20000


def test_assessment_no_activity_and_refusals() -> None:
    definition = DEFINITION
    result = assess_performance(definition, date(2026, 12, 1), date(2026, 12, 31), ())
    assert result.status is SlaStatus.NO_ACTIVITY
    assert result.fill_rate is None and result.on_time_rate is None
    assert result.credit_minor == 0 and result.fill_shortfall is None
    outside = _order("O-9", Urgency.ROUTINE,
                     datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc), (1, 0), None)
    refused("sla_order_outside_period", lambda: assess_performance(
        definition, date(2026, 12, 1), date(2026, 12, 31), (outside,)))
    refused("sla_period_outside_definition", lambda: assess_performance(
        definition, date(2026, 11, 1), date(2026, 11, 30), ()))
    refused("sla_period_inverted", lambda: assess_performance(
        definition, date(2026, 12, 31), date(2026, 12, 1), ()))
    inside = _order("O-1", Urgency.ROUTINE,
                    datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc), (1, 0), None)
    refused("sla_duplicate_order", lambda: assess_performance(
        definition, date(2026, 12, 1), date(2026, 12, 31), (inside, inside)))
    refused("sla_completion_mismatch", lambda: validate_order_performance(
        _order("O-2", Urgency.ROUTINE, inside.placed_at, (2, 1), inside.placed_at)))
    refused("issued_units_out_of_range", lambda: validate_order_performance(
        _order("O-3", Urgency.ROUTINE, inside.placed_at, (1, 2), inside.placed_at)))


def test_measurement_snapshot_and_scorecard() -> None:
    definition = DEFINITION
    assessment = assess_performance(definition, date(2026, 12, 1),
                                    date(2026, 12, 31), ())
    measured_at = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
    record = measurement_from_assessment("M-1", assessment, measured_at,
                                         actor=" nurse-1 ", notes=" quiet ")
    assert record.actor == "nurse-1" and record.notes == "quiet"
    assert record.status is SlaStatus.NO_ACTIVITY and record.breach_codes == ()
    rows = urgency_measurements("M-1", assessment)
    assert [row.urgency for row in rows] == list(Urgency)
    assert all(row.fill_rate is None for row in rows)
    entry = scorecard_entry(definition, date(2026, 12, 1), date(2026, 12, 31), record)
    missing = scorecard_entry(definition, date(2026, 12, 1), date(2026, 12, 31), None)
    assert entry.measured and entry.fill_rate_target == Fraction(19, 20)
    assert not missing.measured and missing.reason_codes == ("measurement_missing",)
    card = build_scorecard("H-1", date(2026, 12, 1), date(2026, 12, 31),
                           (entry, missing))
    assert card.measured_count == 1 and card.missing_count == 1
    assert card.compliant_count == 0 and card.breached_count == 0
    assert card.total_credit_minor == 0 and card.needs_attention
    refused("sla_scorecard_mismatch", lambda: scorecard_entry(
        definition, date(2026, 11, 1), date(2026, 11, 30), record))


def test_delivery_exactness_at_window_boundary() -> None:
    exact = _order("O-EXACT", Urgency.EMERGENCY, DEC10_0900, (1, 1),
                   datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc))
    micro = _order("O-MICRO", Urgency.EMERGENCY, DEC10_0900, (1, 1),
                   datetime(2026, 12, 10, 13, 0, 0, 1, tzinfo=timezone.utc))
    assert exact.delivery_minutes == Fraction(240)
    assert micro.delivery_minutes == Fraction(240) + Fraction(1, 60_000_000)
    result = _assess_december((exact, micro))
    assert result.on_time_orders == 1 and result.late_orders == 1
    assert result.on_time_rate == Fraction(1, 2)
    assert "emergency_delivery_breach" in result.breach_codes


def test_pending_deadline_exactly_at_period_close() -> None:
    # Routine window 4320 minutes from 29 Dec 00:00 ends exactly at
    # the period close instant, so the order is pending, not late.
    waiting = _order("O-WAIT", Urgency.ROUTINE,
                     datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc), (3, 1), None)
    result = _assess_december((waiting,))
    assert result.pending_orders == 1 and result.late_orders == 0
    assert result.on_time_rate is None and result.fill_rate == Fraction(1, 3)
    assert result.breach_codes == ("fill_rate_breach",)
    assert result.credit_minor == 5000


def test_credit_zero_fee_and_zero_cap() -> None:
    free = replace(make_definition(), monthly_fee_minor=0)
    assert credit_for(free, ("fill_rate_breach", "emergency_delivery_breach")) == 0
    uncapped = replace(make_definition(), credit_cap_percent=100)
    assert credit_for(uncapped, ("fill_rate_breach", "on_time_breach",
                                 "emergency_delivery_breach")) == 20000
    assert credit_for(make_definition(), ("measurement_missing",)) == 0


def test_scorecard_counts_mixed_standings() -> None:
    definition = DEFINITION
    breached = assess_performance(
        definition, date(2026, 12, 1), date(2026, 12, 31),
        (_order("O-LATE", Urgency.EMERGENCY,
                DEC10_0900, (2, 0), None),))
    record = measurement_from_assessment(
        "M-BREACH", breached, datetime(2027, 1, 3, tzinfo=timezone.utc), actor=ACTOR)
    entry = scorecard_entry(definition, date(2026, 12, 1), date(2026, 12, 31), record)
    card = build_scorecard("H-1", date(2026, 12, 1), date(2026, 12, 31), (entry,))
    assert card.breached_count == 1 and card.total_credit_minor == 20000
    assert entry.status is SlaStatus.BREACHED and card.needs_attention


def test_credit_breakdown_itemises_and_caps() -> None:
    definition = replace(make_definition(), credit_cap_percent=12)
    breakdown = credit_breakdown(definition, ("fill_rate_breach", "on_time_breach",
                                              "emergency_delivery_breach"))
    assert [(line.breach_code, line.percent, line.amount_minor)
            for line in breakdown.lines] == [
        ("fill_rate_breach", 5, 5000), ("on_time_breach", 5, 5000),
        ("emergency_delivery_breach", 10, 10000)]
    assert breakdown.earned_minor == 20000 and breakdown.cap_minor == 12000
    assert breakdown.credit_minor == 12000 and breakdown.capped
    quiet = credit_breakdown(definition, ())
    assert quiet.lines == () and quiet.credit_minor == 0 and not quiet.capped


def test_previous_month_bounds_and_credit_delta() -> None:
    assert previous_month_bounds(date(2027, 1, 1)) == (date(2026, 12, 1),
                                                       date(2026, 12, 31))
    assert previous_month_bounds(date(2026, 3, 1)) == (date(2026, 2, 1),
                                                       date(2026, 2, 28))
    card = build_scorecard("H-1", date(2026, 12, 1), date(2026, 12, 31), (),
                           previous_credit_minor=5000)
    assert card.credit_delta_minor == -5000
    assert build_scorecard("H-1", date(2026, 12, 1),
                           date(2026, 12, 31), ()).credit_delta_minor is None


def test_at_risk_chase_list_exact_and_sorted() -> None:
    at = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    orders = (
        _order("O-DONE", Urgency.EMERGENCY, DEC10_0900, (1, 1),
               datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)),
        _order("O-LATE", Urgency.EMERGENCY, DEC10_0900, (2, 1), None),
        _order("O-SOON", Urgency.URGENT, DEC10_0900, (4, 0), None),
        _order("O-FAR", Urgency.ROUTINE, DEC10_0900, (1, 0), None),
        _order("O-FUTURE", Urgency.EMERGENCY,
               datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc), (1, 0), None),
    )
    chase = assess_at_risk(make_definition(), orders, at, within_minutes=1440)
    assert [item.order_id for item in chase] == ["O-LATE", "O-SOON"]
    assert chase[0].overdue is False and chase[0].minutes_to_deadline == Fraction(60)
    assert chase[0].remaining_units == 1
    assert chase[1].deadline == datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)
    assert chase[1].minutes_to_deadline == Fraction(1260)
    later = assess_at_risk(make_definition(), orders,
                           datetime(2026, 12, 10, 14, 30, tzinfo=timezone.utc),
                           within_minutes=0)
    assert [item.order_id for item in later] == ["O-LATE"]
    assert later[0].overdue and later[0].minutes_to_deadline == Fraction(-90)
    refused("within_minutes_out_of_range", lambda: assess_at_risk(
        make_definition(), orders, at, within_minutes=-1))


def test_remaining_refusal_branches() -> None:
    refused("invalid_fill_credit_percent", lambda: validate_definition(
        replace(DEFINITION, fill_credit_percent=True)))  # type: ignore[arg-type]
    long_sla = replace(DEFINITION, effective_from=date(2026, 1, 1),
                       effective_to=date(2027, 12, 31))
    refused("sla_period_too_long", lambda: assess_performance(
        long_sla, date(2026, 1, 1), date(2027, 1, 2), ()))
    refused("sla_completion_before_placed", lambda: validate_order_performance(
        _order("O-EARLY", Urgency.ROUTINE, DEC10_0900, (1, 1),
               datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc))))
