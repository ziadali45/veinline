"""Domain: SLA definition validation, windows, credits, months."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import refused
from sla_helpers import make_definition
from veinline.orders import Urgency
from veinline.sla import credit_for, month_bounds, parse_month, validate_definition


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
    definition = make_definition()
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
