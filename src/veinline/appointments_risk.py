"""No-show risk scoring and reminder scheduling for one booking.

The score is exact integer points, every factor named; reminders
follow from the score band and the donor's chosen channel.
History dominates the score, then first-time status, booking lead,
distance, reminder channel, and start timing on a ten-point base.
A reminder that would land at or before booking, or at/after the
start, is dropped rather than sent late; channel ``none`` is silent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from veinline.appointments_booking import ReminderChannel, check_no_show_score, check_prior_counts
from veinline.retention import DistanceBand
from veinline.timeutil import require_all_aware
from veinline.validation import ParseableEnum, require_int_range

NO_SHOW_MODERATE_SCORE, NO_SHOW_HIGH_SCORE, NO_SHOW_CRITICAL_SCORE = 25, 50, 75
EARLY_START_HOUR, LATE_START_HOUR = 8, 17


class NoShowBand(ParseableEnum):
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"

    @classmethod
    def for_score(cls, score: int) -> NoShowBand:
        check_no_show_score(score)
        for band, threshold in ((cls.CRITICAL, NO_SHOW_CRITICAL_SCORE),
                                (cls.HIGH, NO_SHOW_HIGH_SCORE),
                                (cls.MODERATE, NO_SHOW_MODERATE_SCORE)):
            if score >= threshold:
                return band
        return cls.LOW


@dataclass(frozen=True)
class NoShowAssessment:
    score: int
    band: NoShowBand
    factor_points: tuple[tuple[str, int], ...]


_DISTANCE_POINTS = {DistanceBand.NEAR: 0, DistanceBand.MODERATE: 5,
                    DistanceBand.FAR: 10, DistanceBand.UNKNOWN: 4}


_LEAD_POINTS = ((30, 12), (14, 8), (7, 4))


def _lead_points(lead_days: int) -> int:
    return next((points for days, points in _LEAD_POINTS if lead_days >= days), 0)


def _start_hour_points(starts_at: datetime) -> int:
    if starts_at.hour < EARLY_START_HOUR:
        return 6
    return 4 if starts_at.hour >= LATE_START_HOUR else 0


def assess_no_show(*, prior_no_shows: int, prior_attended: int, first_time: bool,
                   lead_days: int, distance_band: DistanceBand,
                   reminder_channel: ReminderChannel,
                   starts_at: datetime) -> NoShowAssessment:
    """Exact integer score 0-100; every point is named in the result.

    History dominates: up to 40 points from the donor's own no-show
    rate (floored), then first-time status, booking lead, distance,
    reminder channel, and start timing on a 10-point base.
    """
    check_prior_counts(prior_no_shows, prior_attended)
    require_int_range(lead_days, "lead_days", minimum=0, maximum=366)
    history_total = prior_no_shows + prior_attended
    history = 40 * prior_no_shows // history_total if history_total else 0
    points = (("base", 10), ("prior_no_show_rate", history),
              ("first_time", 15 if first_time else 0),
              ("lead_days", _lead_points(lead_days)),
              ("distance", _DISTANCE_POINTS[distance_band]),
              ("reminder_channel", reminder_channel.no_show_points),
              ("weekend", 5 if starts_at.weekday() in (5, 6) else 0),
              ("start_hour", _start_hour_points(starts_at)))
    score = min(100, sum(value for _, value in points))
    return NoShowAssessment(score=score, band=NoShowBand.for_score(score),
                            factor_points=points)


class ReminderKind(ParseableEnum):
    CONFIRMATION = "confirmation"
    WEEK_BEFORE = "week_before"
    TWO_DAYS_BEFORE = "two_days_before"
    DAY_BEFORE = "day_before"
    DAY_OF = "day_of"


@dataclass(frozen=True)
class ReminderSlot:
    kind: ReminderKind
    remind_at: datetime
    channel: ReminderChannel


def reminder_schedule(booked_at: datetime, starts_at: datetime,
                      channel: ReminderChannel, score: int) -> tuple[ReminderSlot, ...]:
    """Reminders for one booking, in time order.

    Confirmation goes at booking; then a week and two days before,
    an extra day-before reminder for high no-show scores (50+), and
    a day-of reminder three hours ahead. A reminder that would land
    at or before booking, or at/after the start, is dropped rather
    than sent late; channel ``none`` schedules nothing at all.
    """
    require_all_aware(booked_at, starts_at,
                      message="reminder times must carry a timezone")
    band = NoShowBand.for_score(score)  # also bounds the score
    if channel is ReminderChannel.NONE:
        return ()
    candidates = [(ReminderKind.CONFIRMATION, booked_at),
                  (ReminderKind.WEEK_BEFORE, starts_at - timedelta(days=7)),
                  (ReminderKind.TWO_DAYS_BEFORE, starts_at - timedelta(days=2))]
    if band in (NoShowBand.HIGH, NoShowBand.CRITICAL):
        candidates.append((ReminderKind.DAY_BEFORE, starts_at - timedelta(days=1)))
    candidates.append((ReminderKind.DAY_OF, starts_at - timedelta(hours=3)))
    return tuple(ReminderSlot(kind, moment, channel) for kind, moment in candidates
                 if kind is ReminderKind.CONFIRMATION or booked_at < moment < starts_at)
