"""Domain: committee meeting validation, KPI pack, cadence."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from fractions import Fraction

from committee_helpers import make_meeting
from conftest import refused
from veinline.committee import add_months, cadence_status, validate_meeting


def test_meeting_kpi_pack_exact_fractions() -> None:
    meeting = validate_meeting(make_meeting(chair="  Dr Example  "))
    assert meeting.chair == "Dr Example" and meeting.quorate
    assert meeting.kpi.wastage_rate == Fraction(3, 100)
    assert meeting.kpi.ct_ratio == Fraction(3, 2)
    assert meeting.kpi.single_unit_rate == Fraction(7, 10)
    assert meeting.kpi.breach_codes == ()
    assert meeting.agenda_completeness == 1 and meeting.agenda_missing == ()
    assert meeting.next_due_on == date(2027, 4, 15)


def test_kpi_breaches_and_zero_denominators() -> None:
    breached = make_meeting(issued_units=100, wasted_units=6, crossmatched_units=201,
                            transfused_units=100, transfusion_episodes=50,
                            single_unit_episodes=24)
    assert breached.kpi.breach_codes == (
        "wastage_above_ceiling", "ct_ratio_above_ceiling", "single_unit_below_floor")
    empty = make_meeting(issued_units=0, wasted_units=0, crossmatched_units=0,
                         transfused_units=0, transfusion_episodes=0,
                         single_unit_episodes=0)
    assert empty.kpi.wastage_rate is None and empty.kpi.ct_ratio is None
    assert empty.kpi.single_unit_rate is None and empty.kpi.breach_codes == ()
    at_ceiling = make_meeting(issued_units=100, wasted_units=5, crossmatched_units=200,
                              transfused_units=100, transfusion_episodes=50,
                              single_unit_episodes=25)
    assert at_ceiling.kpi.breach_codes == ()


def test_agenda_completeness_and_quorum() -> None:
    meeting = make_meeting(attendees=4, agenda_items=("kpi_pack", "incidents", "staffing"))
    assert not meeting.quorate
    assert meeting.agenda_completeness == Fraction(2, 5)
    assert meeting.agenda_missing == ("wastage_review", "audit_actions", "policy_review")


def test_meeting_refusals() -> None:
    base = make_meeting()
    cases = [
        ("bad_committee_cadence", {"cadence_months": 4}),
        ("quorum_out_of_range", {"quorum": 0}),
        ("attendees_out_of_range", {"attendees": -1}),
        ("duplicate_agenda_item", {"agenda_items": ("kpi_pack", "kpi_pack")}),
        ("too_many_agenda_items", {"agenda_items": tuple(f"item_{n}" for n in range(21))}),
        ("committee_period_inverted", {"period_start": date(2027, 1, 1)}),
        ("committee_period_not_closed", {"period_end": date(2027, 1, 15)}),
        ("wasted_units_out_of_range", {"wasted_units": -1}),
        ("wasted_exceeds_issued", {"wasted_units": 201}),
        ("single_unit_exceeds_episodes", {"single_unit_episodes": 101}),
        ("episodes_exceed_transfused", {"transfusion_episodes": 161}),
    ]
    for code, overrides in cases:
        refused(code, lambda o=overrides: validate_meeting(replace(base, **o)))  # type: ignore[arg-type]

def test_add_months_exact_calendar_clamping() -> None:
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
    assert add_months(date(2027, 1, 31), 2) == date(2027, 3, 31)
    assert add_months(date(2026, 12, 15), 3) == date(2027, 3, 15)
    assert add_months(date(2026, 10, 31), 6) == date(2027, 4, 30)


def test_cadence_status_expected_late_and_overdue() -> None:
    first = make_meeting("HTC-1", held_on=date(2026, 1, 15))
    second = make_meeting("HTC-2", held_on=date(2026, 5, 20),
                          period_start=date(2026, 1, 1), period_end=date(2026, 3, 31))
    status = cadence_status((second, first), date(2026, 10, 1))
    # Slots anchored 15 Jan quarterly: Jan, Apr, Jul (Oct is after as-of).
    assert status.meetings_held == 2 and status.expected_meetings == 3
    assert status.compliance == Fraction(2, 3)
    assert status.latest_held_on == date(2026, 5, 20)
    assert status.next_due_on == date(2026, 8, 20) and status.days_overdue == 42
    assert status.overdue and status.late_gaps == 1 and status.max_gap_days == 125
    early = cadence_status((first, second), date(2026, 4, 15))
    assert early.meetings_held == 1 and early.expected_meetings == 2
    assert early.days_overdue == 0 and not early.overdue
    none = cadence_status((first,), date(2026, 1, 1))
    assert none.meetings_held == 0 and none.compliance is None
    assert none.next_due_on is None and none.max_gap_days == 0


def test_cadence_extra_meetings_never_exceed_one() -> None:
    meetings = tuple(make_meeting(f"HTC-{n}", held_on=date(2026, month, 15),
                                  period_start=date(2025, 10, 1),
                                  period_end=date(2025, 12, 31))
                     for n, month in enumerate((1, 2, 3), start=1))
    status = cadence_status(meetings, date(2026, 3, 20))
    assert status.expected_meetings == 1 and status.compliance == 1
    assert status.late_gaps == 0 and status.max_gap_days == 31
