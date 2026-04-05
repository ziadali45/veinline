"""Donor appointments and collection-session planning.

A session plan states the chairs and staff rostered for one site
window; capacity is exact integer arithmetic over that window, never
an estimate typed in by hand. Each donation kind occupies a chair, a
nurse, and a screener for a published number of minutes, so the
binding resource (chairs, nurses, or screeners) is whichever runs out
first. Bookings consume exact fractional places against the
whole-blood baseline, which lets a platelet appointment (twice the
chair time) and a plasma appointment (four thirds) share one limit.
Overbooking is a stated percentage of baseline places, floored, so
the number of extra places is reproducible by hand.
The work lives in ``appointments_capacity``, ``appointments_booking``,
``appointments_risk``, and ``appointments_decision``; this module is
the public facade re-exporting them.
"""

from __future__ import annotations

from veinline.appointments_booking import (
    APPOINTMENT_TRANSITIONS,
    Appointment,
    AppointmentStatus,
    BookingEligibility,
    ReminderChannel,
    check_booking_eligibility,
    ensure_appointment_transition,
    lead_days_between,
    validate_appointment,
)
from veinline.appointments_capacity import (
    BASELINE_CHAIR_MINUTES,
    CHAIRS_PER_MEDICAL_OFFICER,
    KIND_POLICIES,
    MAX_CHAIRS,
    MAX_MEDICAL_OFFICERS,
    MAX_NURSES,
    MAX_OVERBOOK_PERCENT,
    MAX_SCREENERS,
    MAX_WINDOW_MINUTES,
    MIN_WINDOW_MINUTES,
    CapacityBreakdown,
    KindPolicy,
    SessionPlan,
    booking_limit_places,
    capacity_places,
    kind_policy,
    overbook_places,
    place_weight,
    session_capacity,
    slot_capacity,
    slot_starts,
    validate_session_plan,
)
from veinline.appointments_decision import (
    BookingDecision,
    BookingOutcomeKind,
    ConcurrencyState,
    check_concurrency,
    confirmed_weight,
    decide_booking,
    expected_attendance,
    expected_no_shows,
    remaining_places,
    waitlist_order,
    waitlist_position,
)
from veinline.appointments_risk import (
    EARLY_START_HOUR,
    LATE_START_HOUR,
    NO_SHOW_CRITICAL_SCORE,
    NO_SHOW_HIGH_SCORE,
    NO_SHOW_MODERATE_SCORE,
    NoShowAssessment,
    NoShowBand,
    ReminderKind,
    ReminderSlot,
    assess_no_show,
    reminder_schedule,
)

__all__ = [
    "APPOINTMENT_TRANSITIONS", "BASELINE_CHAIR_MINUTES", "CHAIRS_PER_MEDICAL_OFFICER",
    "EARLY_START_HOUR", "KIND_POLICIES", "LATE_START_HOUR", "MAX_CHAIRS",
    "MAX_MEDICAL_OFFICERS", "MAX_NURSES", "MAX_OVERBOOK_PERCENT", "MAX_SCREENERS",
    "MAX_WINDOW_MINUTES", "MIN_WINDOW_MINUTES", "NO_SHOW_CRITICAL_SCORE",
    "NO_SHOW_HIGH_SCORE", "NO_SHOW_MODERATE_SCORE", "Appointment", "AppointmentStatus",
    "BookingDecision", "BookingEligibility", "BookingOutcomeKind", "CapacityBreakdown",
    "ConcurrencyState", "KindPolicy", "NoShowAssessment", "NoShowBand", "ReminderChannel",
    "ReminderKind", "ReminderSlot", "SessionPlan", "assess_no_show", "booking_limit_places",
    "capacity_places", "check_booking_eligibility", "check_concurrency", "confirmed_weight",
    "decide_booking", "ensure_appointment_transition", "expected_attendance",
    "expected_no_shows", "kind_policy", "lead_days_between", "overbook_places",
    "place_weight", "remaining_places", "reminder_schedule", "session_capacity",
    "slot_capacity", "slot_starts", "validate_appointment", "validate_session_plan",
    "waitlist_order", "waitlist_position",
]
