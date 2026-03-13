"""Stored SLA measurement: a period verdict snapshotted whole.

Rates and shortfalls keep their exact fraction values, so a disputed
scorecard reads back the numbers the credit was computed from. Split
out of ``sla``, which re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.records import Noted
from veinline.sla_assessment import (
    BreachVerdict,
    DeliveryStats,
    PerformanceAssessment,
    PeriodOutcome,
    RateCounts,
    counts_of,
)
from veinline.timeutil import require_aware
from veinline.validation import require_identifier


@dataclass(frozen=True, kw_only=True)
class MeasurementRef:
    """Stored measurement identifier a record or urgency row names."""

    measurement_id: str


@dataclass(frozen=True)
class SlaMeasurement(RateCounts, BreachVerdict, Noted, PeriodOutcome,
                     MeasurementRef):
    """A stored period verdict: the assessment, snapshotted whole.

    Rates and shortfalls are stored as exact fraction text, so the
    scorecard a hospital disputes next quarter reads back the same
    numbers the credit was computed from.
    """

    measured_at: datetime
    actor: str


@dataclass(frozen=True)
class UrgencyMeasurement(RateCounts, DeliveryStats, MeasurementRef):
    """One urgency row of a stored measurement."""


def measurement_from_assessment(measurement_id: str, assessment: PerformanceAssessment,
                                measured_at: datetime, *, actor: str,
                                notes: str = "") -> SlaMeasurement:
    require_aware(measured_at)
    return SlaMeasurement(
        assessment.status, measured_at, actor.strip(), notes=notes.strip(),
        measurement_id=require_identifier(measurement_id, "measurement_id"),
        reason_codes=assessment.reason_codes, sla_id=assessment.sla_id,
        hospital_id=assessment.hospital_id, period_start=assessment.period_start,
        period_end=assessment.period_end, fill_shortfall=assessment.fill_shortfall,
        on_time_shortfall=assessment.on_time_shortfall,
        credit_minor=assessment.credit_minor,
        monthly_fee_minor=assessment.monthly_fee_minor,
        **counts_of(assessment))  # type: ignore[arg-type]


def urgency_measurements(measurement_id: str,
                         assessment: PerformanceAssessment) -> tuple[UrgencyMeasurement, ...]:
    return tuple(UrgencyMeasurement(
        measurement_id=measurement_id, urgency=part.urgency,
        mean_delivery_minutes=part.mean_delivery_minutes,
        worst_delivery_minutes=part.worst_delivery_minutes,
        **counts_of(part))  # type: ignore[arg-type]
        for part in assessment.by_urgency)
