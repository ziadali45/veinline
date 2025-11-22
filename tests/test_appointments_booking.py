"""Booking rules: interval eligibility and the exact no-show score."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from appointments_helpers import PLAN_START, make_appointment
from conftest import make_donor, refused
from veinline.appointments import (
    AppointmentStatus,
    BookingEligibility,
    NoShowAssessment,
    NoShowBand,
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


def _check(donor: object, kind: DonationType, **changes: object) -> BookingEligibility:
    inputs: dict[str, object] = {"on": ON, "last_relevant_on": None}
    inputs.update(changes)
    return check_booking_eligibility(donor, kind, **inputs)  # type: ignore[arg-type]
START = PLAN_START  # a Monday


def test_interval_not_met_names_earliest_date() -> None:
    result = _check(make_donor(), DonationType.WHOLE_BLOOD,
                    last_relevant_on=date(2026, 12, 1))
    assert not result.eligible and result.reason_codes == ("interval_not_met",)
    assert (result.earliest_on, result.reassess_on) == (date(2027, 2, 23),) * 2


def test_interval_met_exactly_on_earliest_date() -> None:
    result = _check(make_donor(), DonationType.PLATELET_APHERESIS,
                    last_relevant_on=date(2026, 12, 28))
    assert result.eligible and result.earliest_on == ON


def test_deferral_age_and_weight_reasons_accumulate() -> None:
    donor = replace(make_donor(weight_kg=45.0), deferred_until=date(2027, 2, 1),
                    deferral_reason="travel")
    result = _check(donor, DonationType.PLASMA_APHERESIS)
    assert result.reason_codes == ("temporarily_deferred", "under_minimum_weight")
    assert result.reassess_on == date(2027, 2, 1) and result.earliest_on is None


def test_permanent_deferral_has_no_reassess_date() -> None:
    donor = replace(make_donor(), permanently_deferred=True,
                    deferral_reason="confirmed marker")
    result = _check(donor, DonationType.WHOLE_BLOOD,
                    last_relevant_on=date(2027, 1, 1))
    assert result.reason_codes == ("permanently_deferred", "interval_not_met")
    assert result.reassess_on is None


def test_platelet_annual_limit_blocks_booking() -> None:
    result = _check(make_donor(), DonationType.PLATELET_APHERESIS,
                    platelet_donations_last_year=24)
    assert result.reason_codes == ("platelet_annual_limit_reached",)


def _assess(**changes: object) -> NoShowAssessment:
    inputs: dict[str, object] = {
        "prior_no_shows": 0, "prior_attended": 0, "first_time": False, "lead_days": 0,
        "distance_band": DistanceBand.NEAR, "reminder_channel": ReminderChannel.SMS,
        "starts_at": START}
    inputs.update(changes)
    return assess_no_show(**inputs)  # type: ignore[arg-type]


def test_no_show_score_exact_factor_points() -> None:
    assessed = _assess(
        prior_no_shows=1, prior_attended=3, first_time=True, lead_days=20,
        distance_band=DistanceBand.FAR, reminder_channel=ReminderChannel.NONE)
    # base 10 + history 40*1//4=10 + first 15 + lead 8 + far 10 + none 8
    assert assessed.score == 61 and assessed.band is NoShowBand.HIGH
    assert dict(assessed.factor_points)["prior_no_show_rate"] == 10
    assert sum(points for _, points in assessed.factor_points) == 61


def test_no_show_score_caps_at_100_and_bands() -> None:
    saturday_early = datetime(2027, 1, 16, 7, 0, tzinfo=timezone.utc)
    assessed = _assess(
        prior_no_shows=9, prior_attended=1, first_time=True, lead_days=40,
        distance_band=DistanceBand.FAR, reminder_channel=ReminderChannel.NONE,
        starts_at=saturday_early)
    assert assessed.score == 100 and assessed.band is NoShowBand.CRITICAL
    assert _assess().score == 10
    assert NoShowBand.for_score(24) is NoShowBand.LOW
    assert NoShowBand.for_score(25) is NoShowBand.MODERATE
    assert NoShowBand.for_score(75) is NoShowBand.CRITICAL


@pytest.mark.parametrize(("changes", "code"), [
    ({"lead_days": -1}, "lead_days_out_of_range"),
    ({"prior_no_shows": -1}, "prior_no_shows_out_of_range"),
])
def test_no_show_factors_refuse_negative_counts(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: _assess(**changes))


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


@pytest.mark.parametrize(("lead_days", "points"), [
    (0, 0), (6, 0), (7, 4), (13, 4), (14, 8), (29, 8), (30, 12), (90, 12)])
def test_lead_day_points_at_boundaries(lead_days: int, points: int) -> None:
    assessed = _assess(lead_days=lead_days)
    assert dict(assessed.factor_points)["lead_days"] == points
    assert assessed.score == 10 + points


@pytest.mark.parametrize(("channel", "points"), [
    (ReminderChannel.NONE, 8), (ReminderChannel.POST, 5),
    (ReminderChannel.PHONE, 2), (ReminderChannel.SMS, 0),
    (ReminderChannel.EMAIL, 0)])
def test_reminder_channel_points(channel: ReminderChannel, points: int) -> None:
    assert channel.no_show_points == points
    assert _assess(reminder_channel=channel).score == 10 + points


@pytest.mark.parametrize(("band", "points"), [
    (DistanceBand.NEAR, 0), (DistanceBand.MODERATE, 5),
    (DistanceBand.FAR, 10), (DistanceBand.UNKNOWN, 4)])
def test_distance_band_points(band: DistanceBand, points: int) -> None:
    assessed = _assess(distance_band=band)
    assert dict(assessed.factor_points)["distance"] == points


@pytest.mark.parametrize(("hour", "points"), [(7, 6), (8, 0), (16, 0), (17, 4), (20, 4)])
def test_start_hour_points(hour: int, points: int) -> None:
    assessed = _assess(starts_at=START.replace(hour=hour))
    assert dict(assessed.factor_points)["start_hour"] == points


def test_history_rate_floors_exactly() -> None:
    assessed = _assess(prior_no_shows=1, prior_attended=6)
    assert dict(assessed.factor_points)["prior_no_show_rate"] == 5  # floor(40/7)
    perfect = _assess(prior_no_shows=0, prior_attended=12)
    assert dict(perfect.factor_points)["prior_no_show_rate"] == 0
    assert perfect.score == 10 and perfect.band is NoShowBand.LOW


def test_age_and_missing_weight_block_booking() -> None:
    young = _check(make_donor(date_of_birth=date(2012, 5, 1), weight_kg=None),
                   DonationType.WHOLE_BLOOD)
    assert young.reason_codes == ("under_minimum_age", "weight_not_recorded")
    old = _check(make_donor(date_of_birth=date(1950, 5, 1)),
                 DonationType.WHOLE_BLOOD)
    assert old.reason_codes == ("over_maximum_age",)
    assert AppointmentStatus.BOOKED.is_active
    assert not AppointmentStatus.ATTENDED.is_active
