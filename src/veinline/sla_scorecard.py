"""Monthly SLA scorecard: every agreement a hospital held, judged.

One entry per definition for the month; an unmeasured agreement is
its own flag, never silently compliant. Split out of ``sla``, which
re-exports these names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline.failures import reject
from veinline.records import Reasoned
from veinline.sla_assessment import RatePair
from veinline.sla_definition import (
    CreditAmount,
    HospitalContractRef,
    SlaDefinition,
    SlaStatus,
    SlaTargets,
)
from veinline.sla_measurement import SlaMeasurement


@dataclass(frozen=True, kw_only=True)
class MonthScope:
    """Hospital and month bounds a scorecard and its entries share."""

    hospital_id: str
    month_start: date
    month_end: date


@dataclass(frozen=True)
class ScorecardEntry(Reasoned, MonthScope, SlaTargets, RatePair, HospitalContractRef,
                     CreditAmount):
    """One SLA's standing for one month; unmeasured is its own flag."""

    sla_id: str
    measured: bool
    measurement_id: str | None
    status: SlaStatus | None


@dataclass(frozen=True)
class MonthlyScorecard(MonthScope):
    """Every SLA a hospital held in a month, judged together."""

    entries: tuple[ScorecardEntry, ...]
    measured_count: int
    compliant_count: int
    breached_count: int
    missing_count: int
    total_credit_minor: int
    previous_credit_minor: int | None = None

    @property
    def credit_delta_minor(self) -> int | None:
        """Credit change vs last month; None without a comparable base."""
        if self.previous_credit_minor is None:
            return None
        return self.total_credit_minor - self.previous_credit_minor

    @property
    def needs_attention(self) -> bool:
        return any(not entry.measured or entry.status is not SlaStatus.COMPLIANT
                   for entry in self.entries)


def scorecard_entry(definition: SlaDefinition, month_start: date, month_end: date,
                    measurement: SlaMeasurement | None) -> ScorecardEntry:
    """Pair a definition with its month measurement, or its absence."""
    if measurement is not None and (
            measurement.sla_id != definition.sla_id
            or not month_start <= measurement.period_start
            or not measurement.period_end <= month_end):
        reject(f"measurement {measurement.measurement_id} is not "
               f"{definition.sla_id} for {month_start.isoformat()}",
               "sla_scorecard_mismatch")
    codes = measurement.reason_codes if measurement else ("measurement_missing",)
    return ScorecardEntry(
        definition.sla_id, measurement is not None,
        measurement.measurement_id if measurement else None,
        measurement.status if measurement else None, reason_codes=codes,
        contract_id=definition.contract_id,
        credit_minor=measurement.credit_minor if measurement else 0,
        fill_rate=measurement.fill_rate if measurement else None,
        on_time_rate=measurement.on_time_rate if measurement else None,
        hospital_id=definition.hospital_id, month_start=month_start,
        month_end=month_end, fill_rate_target=definition.fill_rate_target,
        on_time_target=definition.on_time_target)


def build_scorecard(hospital_id: str, month_start: date, month_end: date,
                    entries: tuple[ScorecardEntry, ...], *,
                    previous_credit_minor: int | None = None) -> MonthlyScorecard:
    return MonthlyScorecard(
        entries,
        sum(1 for entry in entries if entry.measured),
        sum(1 for entry in entries if entry.status is SlaStatus.COMPLIANT),
        sum(1 for entry in entries if entry.status is SlaStatus.BREACHED),
        sum(1 for entry in entries if not entry.measured),
        sum(entry.credit_minor for entry in entries),
        previous_credit_minor=previous_credit_minor, hospital_id=hospital_id,
        month_start=month_start, month_end=month_end)
