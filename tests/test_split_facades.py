"""Public facades for the split rostering and appointments modules.

The split moved definitions into seam modules; every name that was
importable from ``veinline.rostering`` or ``veinline.appointments``
before the split must still be importable from the facade, and must
be the very object the seam module defines, not a copy or wrapper.
"""

from __future__ import annotations

from types import ModuleType

import pytest

from veinline import (
    appointments,
    appointments_booking,
    appointments_capacity,
    appointments_decision,
    appointments_risk,
    rostering,
    rostering_coverage,
    rostering_evaluation,
    rostering_model,
)

ROSTERING_EXPORTS: dict[str, ModuleType] = {
    **dict.fromkeys(
        ("MAX_ROSTER_DAYS", "MAX_SHIFT_MINUTES", "Roster", "RosterAssignment",
         "RosterBundle", "RosterShift", "ShiftRequirement", "StaffAvailability",
         "WorkingTimeRules", "shift_minutes", "validate_bundle", "validate_rules"),
        rostering_model),
    **dict.fromkeys(
        ("NIGHT_SHIFT_MINUTES", "Fairness", "RequirementCoverage", "ShiftCoverage",
         "StaffLoad", "Violation", "fairness_of", "is_night_shift", "night_date",
         "night_minutes", "requirement_coverage", "shift_coverage", "staff_loads"),
        rostering_coverage),
    **dict.fromkeys(
        ("RosterEvaluation", "evaluate_roster"), rostering_evaluation),
}

APPOINTMENTS_EXPORTS: dict[str, ModuleType] = {
    **dict.fromkeys(
        ("BASELINE_CHAIR_MINUTES", "CHAIRS_PER_MEDICAL_OFFICER", "KIND_POLICIES",
         "MAX_CHAIRS", "MAX_MEDICAL_OFFICERS", "MAX_NURSES", "MAX_OVERBOOK_PERCENT",
         "MAX_SCREENERS", "MAX_WINDOW_MINUTES", "MIN_WINDOW_MINUTES",
         "CapacityBreakdown", "KindPolicy", "SessionPlan", "booking_limit_places",
         "capacity_places", "kind_policy", "overbook_places", "place_weight",
         "session_capacity", "slot_capacity", "slot_starts", "validate_session_plan"),
        appointments_capacity),
    **dict.fromkeys(
        ("APPOINTMENT_TRANSITIONS", "Appointment", "AppointmentStatus",
         "BookingEligibility", "ReminderChannel", "check_booking_eligibility",
         "ensure_appointment_transition", "lead_days_between", "validate_appointment"),
        appointments_booking),
    **dict.fromkeys(
        ("EARLY_START_HOUR", "LATE_START_HOUR", "NO_SHOW_CRITICAL_SCORE",
         "NO_SHOW_HIGH_SCORE", "NO_SHOW_MODERATE_SCORE", "NoShowAssessment",
         "NoShowBand", "ReminderKind", "ReminderSlot", "assess_no_show",
         "reminder_schedule"),
        appointments_risk),
    **dict.fromkeys(
        ("BookingDecision", "BookingOutcomeKind", "ConcurrencyState",
         "check_concurrency", "confirmed_weight", "decide_booking",
         "expected_attendance", "expected_no_shows", "remaining_places",
         "waitlist_order", "waitlist_position"),
        appointments_decision),
}


@pytest.mark.parametrize(
    ("facade", "exports"),
    [(rostering, ROSTERING_EXPORTS), (appointments, APPOINTMENTS_EXPORTS)],
    ids=("rostering", "appointments"),
)
def test_facade_reexports_the_pre_split_names(
        facade: ModuleType, exports: dict[str, ModuleType]) -> None:
    assert set(facade.__all__) == set(exports)
    assert len(facade.__all__) == len(exports)
    for name, seam in exports.items():
        assert getattr(facade, name) is getattr(seam, name), name


def test_seam_helpers_stay_out_of_the_facades() -> None:
    assert "distinct_slots" not in rostering.__all__
    assert "staff_pool" not in rostering.__all__
    assert "check_prior_counts" not in appointments.__all__
    assert "check_no_show_score" not in appointments.__all__
