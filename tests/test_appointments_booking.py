"""Booking rules: interval eligibility and the exact no-show score."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from appointments_helpers import make_appointment
from conftest import make_donor, refused
from veinline.appointments import (
    AppointmentStatus,
    NoShowBand,
    NoShowFactors,
    ReminderChannel,
    assess_no_show,
    check_booking_eligibility,
    ensure_appointment_transition,
    lead_days_between,
    validate_appointment,
)
from veinline.donations import DonationType
from veinline.retention import DistanceBand

ON = date(2027, 1, 11)
START = datetime(2027, 1, 11, 9, 0, tzinfo=timezone.utc)  # a Monday


def test_interval_not_met_names_earliest_date() -> None:
    result = check_booking_eligibility(
        make_donor(), DonationType.WHOLE_BLOOD, on=ON,
        last_relevant_on=date(2026, 12, 1))
    assert not result.eligible and result.reason_codes == ("interval_not_met",)
    assert result.earliest_on == date(2027, 2, 24)  # 84 days after 1 Dec
    assert result.reassess_on == date(2027, 2, 24)


def test_interval_met_exactly_on_earliest_date() -> None:
    result = check_booking_eligibility(
        make_donor(), DonationType.PLATELET_APHERESIS, on=ON,
        last_relevant_on=date(2026, 12, 28))
    assert result.eligible and result.earliest_on == ON


def test_deferral_age_and_weight_reasons_accumulate() -> None:
    donor = replace(make_donor(weight_kg=45.0), deferred_until=date(2027, 2, 1),
                    deferral_reason="travel")
    result = check_booking_eligibility(donor, DonationType.PLASMA_APHERESIS,
                                       on=ON, last_relevant_on=None)
    assert result.reason_codes == ("temporarily_deferred", "under_minimum_weight")
    assert result.reassess_on == date(2027, 2, 1) and result.earliest_on is None


def test_permanent_deferral_has_no_reassess_date() -> None:
    donor = replace(make_donor(), permanently_deferred=True,
                    deferral_reason="confirmed marker")
    result = check_booking_eligibility(donor, DonationType.WHOLE_BLOOD, on=ON,
                                       last_relevant_on=date(2027, 1, 1))
    assert result.reason_codes == ("permanently_deferred", "interval_not_met")
    assert result.reassess_on is None


def test_platelet_annual_limit_blocks_booking() -> None:
    result = check_booking_eligibility(
        make_donor(), DonationType.PLATELET_APHERESIS, on=ON,
        last_relevant_on=None, platelet_donations_last_year=24)
    assert result.reason_codes == ("platelet_annual_limit_reached",)


def _factors(**changes: object) -> NoShowFactors:
    base = NoShowFactors(prior_no_shows=0, prior_attended=0, first_time=False,
                         lead_days=0, distance_band=DistanceBand.NEAR,
                         reminder_channel=ReminderChannel.SMS, starts_at=START)
    return replace(base, **changes)  # type: ignore[arg-type]


def test_no_show_score_exact_factor_points() -> None:
    assessed = assess_no_show(_factors(
        prior_no_shows=1, prior_attended=3, first_time=True, lead_days=20,
        distance_band=DistanceBand.FAR, reminder_channel=ReminderChannel.NONE))
    # base 10 + history 40*1//4=10 + first 15 + lead 8 + far 10 + none 8
    assert assessed.score == 61 and assessed.band is NoShowBand.HIGH
    assert dict(assessed.factor_points)["prior_no_show_rate"] == 10
    assert sum(points for _, points in assessed.factor_points) == 61


def test_no_show_score_caps_at_100_and_bands() -> None:
    saturday_early = datetime(2027, 1, 16, 7, 0, tzinfo=timezone.utc)
    assessed = assess_no_show(_factors(
        prior_no_shows=9, prior_attended=1, first_time=True, lead_days=40,
        distance_band=DistanceBand.FAR, reminder_channel=ReminderChannel.NONE,
        starts_at=saturday_early))
    assert assessed.score == 100 and assessed.band is NoShowBand.CRITICAL
    assert assess_no_show(_factors()).score == 10
    assert NoShowBand.for_score(24) is NoShowBand.LOW
    assert NoShowBand.for_score(25) is NoShowBand.MODERATE
    assert NoShowBand.for_score(75) is NoShowBand.CRITICAL


@pytest.mark.parametrize(("changes", "code"), [
    ({"lead_days": -1}, "lead_days_out_of_range"),
    ({"prior_no_shows": -1}, "prior_no_shows_out_of_range"),
])
def test_no_show_factors_refuse_negative_counts(
        changes: dict[str, object], code: str) -> None:
    refused(code, lambda: assess_no_show(_factors(**changes)))


def test_appointment_validation_and_transitions() -> None:
    appointment = validate_appointment(make_appointment(notes="  bring card "))
    assert appointment.notes == "bring card"
    assert appointment.ends_at == datetime(2027, 1, 11, 9, 45, tzinfo=timezone.utc)
    assert lead_days_between(appointment.booked_at, appointment.starts_at) == 7
    refused("lead_days_mismatch",
            lambda: validate_appointment(make_appointment(lead_days=6)))
    refused("booked_after_start", lambda: validate_appointment(
        make_appointment(booked_at=START.replace(hour=10), lead_days=0)))
    ensure_appointment_transition(AppointmentStatus.WAITLISTED,
                                  AppointmentStatus.BOOKED)
    refused("invalid_appointment_transition", lambda: ensure_appointment_transition(
        AppointmentStatus.ATTENDED, AppointmentStatus.BOOKED))
