"""Reporting row and report records.

Split from veinline.reporting_store, which keeps the queries and
re-exports these names."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.donations import DonationType
from veinline.failures import reject
from veinline.forecasting import (
    CollectionBalance,
    collection_balance,
    wastage_rate,
)
from veinline.validation import ParseableEnum

MAX_PERIOD_DAYS = 3662  # ten years of daily reporting, leap days included


class PeriodGranularity(ParseableEnum):
    DAY = "day"
    WEEK = "week"  # ISO-style label from SQLite %W: Monday-first weeks
    MONTH = "month"

    @property
    def strftime(self) -> str:
        return {"day": "%Y-%m-%d", "week": "%Y-W%W", "month": "%Y-%m"}[self.value]


def _cell(row: sqlite3.Row) -> tuple[ComponentType, BloodGroup]:
    """The component/group cell a grouped row belongs to."""
    return (ComponentType.parse(str(row["component_type"])),
            BloodGroup.parse(str(row["blood_group"])))


def require_period(date_from: date, date_to: date) -> tuple[str, str]:
    """Validate an inclusive report period, returning its ISO bounds."""
    if date_to < date_from:
        reject("report end must not be before its start", "bad_report_range")
    if (date_to - date_from).days + 1 > MAX_PERIOD_DAYS:
        reject(f"report period exceeds {MAX_PERIOD_DAYS} days", "report_range_too_long")
    return date_from.isoformat(), date_to.isoformat()


@dataclass(frozen=True)
class CollectionRow:
    period: str
    site: str
    donation_type: DonationType
    donations: int
    donors: int
    volume_ml: int


@dataclass(frozen=True)
class IssueRow:
    hospital_id: str
    hospital_name: str
    component_type: ComponentType
    blood_group: BloodGroup
    issue_notes: int
    units: int


@dataclass(frozen=True)
class WastageRow:
    component_type: ComponentType
    blood_group: BloodGroup
    issued: int
    expired: int
    discarded: int

    @property
    def rate(self) -> Fraction | None:
        return wastage_rate(issued=self.issued, expired=self.expired, discarded=self.discarded)


@dataclass(frozen=True)
class LapsedDonor:
    donor_id: str
    last_donation_on: date
    donations: int


@dataclass(frozen=True)
class RetentionReport:
    as_of: date
    lapsed_days: int
    total_donors: int
    repeat_donors: int
    lapsed_count: int
    lapsed: tuple[LapsedDonor, ...]  # longest-lapsed first, capped by limit

    @property
    def repeat_rate(self) -> Fraction | None:
        if self.total_donors == 0:
            return None
        return Fraction(self.repeat_donors, self.total_donors)


@dataclass(frozen=True)
class TurnaroundReport:
    releases: int
    median_seconds: Fraction | None
    mean_seconds: Fraction | None
    fastest_seconds: int | None
    slowest_seconds: int | None


@dataclass(frozen=True)
class CoverRow:
    """One cell's shelf, target, and forecast demand, exactly."""

    component_type: ComponentType
    blood_group: BloodGroup
    available: int
    target: int
    history_units: int
    forecast_daily: Fraction
    horizon_demand_units: int
    cover: Fraction | None  # exact days of cover; None at zero demand
    desired_units: int
    reorder_units: int

    @property
    def below_target(self) -> bool:
        return self.available < self.target

    @property
    def forecast_shortage(self) -> bool:
        return self.horizon_demand_units > self.available

    @property
    def flagged(self) -> bool:
        return self.below_target or self.forecast_shortage


@dataclass(frozen=True)
class BalanceRow:
    blood_group: BloodGroup
    collected_donations: int
    issued_units: int

    @property
    def balance(self) -> CollectionBalance:
        return collection_balance(self.collected_donations, self.issued_units)


