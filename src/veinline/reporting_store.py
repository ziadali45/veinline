"""Read-only operational reporting over the shared store.

Every report is grouped in SQL (no row-by-row Python aggregation and
no N+1); Python only shapes grouped rows and applies the exact
fraction arithmetic from :mod:`veinline.forecasting`. Nothing here
mutates, so no actor is required, matching the other read paths.
Periods are inclusive calendar dates over stored UTC timestamps.
Expiry/discard timing comes from the audit trail, the only place a
unit's leaving-stock instant is recorded; issued timing is the
issue note's ``issued_at``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.donations import DonationType
from veinline.failures import reject
from veinline.forecasting import (
    CollectionBalance,
    collection_balance,
    median_fraction,
    wastage_rate,
)
from veinline.repository import Repository
from veinline.validation import ParseableEnum, require_int_range, validate_page

MAX_PERIOD_DAYS = 3662  # ten years of daily reporting, leap days included
UNSITED = "(no session)"


class PeriodGranularity(ParseableEnum):
    DAY = "day"
    WEEK = "week"  # ISO-style label from SQLite %W: Monday-first weeks
    MONTH = "month"

    @property
    def strftime(self) -> str:
        return {"day": "%Y-%m-%d", "week": "%Y-W%W", "month": "%Y-%m"}[self.value]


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
class BalanceRow:
    blood_group: BloodGroup
    collected_donations: int
    issued_units: int

    @property
    def balance(self) -> CollectionBalance:
        return collection_balance(self.collected_donations, self.issued_units)


class ReportingStore(Repository):
    """Grouped operational reports; reads only, never audited writes."""

    def collections(self, date_from: date, date_to: date, *,
                    granularity: PeriodGranularity = PeriodGranularity.DAY
                    ) -> tuple[CollectionRow, ...]:
        """Donations by period, collection site, and donation type."""
        start, end = require_period(date_from, date_to)
        rows = self._query(
            "SELECT strftime(?, d.collected_at) AS period,"
            f" COALESCE(s.site_name, '{UNSITED}') AS site, d.donation_type,"
            " COUNT(*) AS donations, COUNT(DISTINCT d.donor_id) AS donors,"
            " SUM(d.volume_ml) AS volume_ml FROM donations d"
            " LEFT JOIN collection_sessions s ON s.session_id = d.session_id"
            " WHERE substr(d.collected_at, 1, 10) BETWEEN ? AND ?"
            " GROUP BY period, site, d.donation_type ORDER BY period, site, d.donation_type",
            (granularity.strftime, start, end))
        return tuple(CollectionRow(str(r["period"]), str(r["site"]),
                                   DonationType.parse(str(r["donation_type"])),
                                   int(r["donations"]), int(r["donors"]), int(r["volume_ml"]))
                     for r in rows)

    def issues(self, date_from: date, date_to: date) -> tuple[IssueRow, ...]:
        """Issued units by hospital, component type, and blood group."""
        start, end = require_period(date_from, date_to)
        rows = self._query(
            "SELECT i.hospital_id, h.name AS hospital_name, u.component_type, u.blood_group,"
            " COUNT(DISTINCT i.issue_id) AS issue_notes, COUNT(*) AS units"
            " FROM issues i JOIN hospitals h ON h.hospital_id = i.hospital_id"
            " JOIN issue_units iu ON iu.issue_id = i.issue_id"
            " JOIN component_units u ON u.unit_id = iu.unit_id"
            " WHERE substr(i.issued_at, 1, 10) BETWEEN ? AND ?"
            " GROUP BY i.hospital_id, h.name, u.component_type, u.blood_group"
            " ORDER BY i.hospital_id, u.component_type, u.blood_group", (start, end))
        return tuple(IssueRow(str(r["hospital_id"]), str(r["hospital_name"]),
                              ComponentType.parse(str(r["component_type"])),
                              BloodGroup.parse(str(r["blood_group"])),
                              int(r["issue_notes"]), int(r["units"])) for r in rows)

    def wastage(self, date_from: date, date_to: date) -> tuple[WastageRow, ...]:
        """Issued vs expired/discarded per cell, with exact wastage rate.

        A unit counts once per outcome even if its audit trail somehow
        repeats the event; cells with no resolved unit are omitted.
        """
        start, end = require_period(date_from, date_to)
        rows = self._query(
            "WITH issued AS (SELECT u.component_type, u.blood_group, COUNT(*) AS n"
            " FROM issues i JOIN issue_units iu ON iu.issue_id = i.issue_id"
            " JOIN component_units u ON u.unit_id = iu.unit_id"
            " WHERE substr(i.issued_at, 1, 10) BETWEEN ? AND ?"
            " GROUP BY u.component_type, u.blood_group),"
            " wasted AS (SELECT u.component_type, u.blood_group,"
            " COUNT(DISTINCT CASE WHEN a.action IN ('inventory.expire', 'component.expire')"
            " THEN u.unit_id END) AS expired,"
            " COUNT(DISTINCT CASE WHEN a.action IN"
            " ('component.discard', 'component.discarded', 'unit.return_discarded')"
            " THEN u.unit_id END) AS discarded"
            " FROM audit_log a JOIN component_units u ON u.unit_id = a.entity_id"
            " WHERE a.entity_type = 'component_unit'"
            " AND substr(a.occurred_at, 1, 10) BETWEEN ? AND ?"
            " GROUP BY u.component_type, u.blood_group),"
            " cells AS (SELECT component_type, blood_group FROM issued"
            " UNION SELECT component_type, blood_group FROM wasted)"
            " SELECT c.component_type, c.blood_group, COALESCE(i.n, 0) AS issued,"
            " COALESCE(w.expired, 0) AS expired, COALESCE(w.discarded, 0) AS discarded"
            " FROM cells c LEFT JOIN issued i ON i.component_type = c.component_type"
            " AND i.blood_group = c.blood_group"
            " LEFT JOIN wasted w ON w.component_type = c.component_type"
            " AND w.blood_group = c.blood_group"
            " ORDER BY c.component_type, c.blood_group", (start, end, start, end))
        return tuple(WastageRow(ComponentType.parse(str(r["component_type"])),
                                BloodGroup.parse(str(r["blood_group"])), int(r["issued"]),
                                int(r["expired"]), int(r["discarded"])) for r in rows)

    def collection_balance(self, date_from: date, date_to: date) -> tuple[BalanceRow, ...]:
        """Donations collected vs units issued, by blood group.

        The two sides count different things (one donation yields
        several units), so the ratio is a supply-pressure indicator,
        not a yield; the guide states this where operators read it.
        """
        start, end = require_period(date_from, date_to)
        rows = self._query(
            "WITH collected AS (SELECT blood_group, COUNT(*) AS n FROM donations"
            " WHERE substr(collected_at, 1, 10) BETWEEN ? AND ? GROUP BY blood_group),"
            " issued AS (SELECT u.blood_group, COUNT(*) AS n FROM issues i"
            " JOIN issue_units iu ON iu.issue_id = i.issue_id"
            " JOIN component_units u ON u.unit_id = iu.unit_id"
            " WHERE substr(i.issued_at, 1, 10) BETWEEN ? AND ? GROUP BY u.blood_group),"
            " groups_seen AS (SELECT blood_group FROM collected"
            " UNION SELECT blood_group FROM issued)"
            " SELECT g.blood_group, COALESCE(c.n, 0) AS collected, COALESCE(i.n, 0) AS issued"
            " FROM groups_seen g LEFT JOIN collected c ON c.blood_group = g.blood_group"
            " LEFT JOIN issued i ON i.blood_group = g.blood_group ORDER BY g.blood_group",
            (start, end, start, end))
        return tuple(BalanceRow(BloodGroup.parse(str(r["blood_group"])), int(r["collected"]),
                                int(r["issued"])) for r in rows)

    def retention(self, *, as_of: date, lapsed_days: int = 365,
                  limit: int = 100) -> RetentionReport:
        """Repeat-donor rate and lapsed donors as of a date.

        Only donations on or before ``as_of`` count. A donor is
        lapsed when their last donation is at least ``lapsed_days``
        before ``as_of``; the list is longest-lapsed first.
        """
        window = require_int_range(lapsed_days, "lapsed_days", minimum=1, maximum=36_500)
        validate_page(limit, 0)
        cutoff = (as_of - timedelta(days=window)).isoformat()
        per_donor = ("WITH per_donor AS (SELECT donor_id, COUNT(*) AS donations,"
                     " MAX(substr(collected_at, 1, 10)) AS last_on FROM donations"
                     " WHERE substr(collected_at, 1, 10) <= ? GROUP BY donor_id)")
        summary = self._query_one(
            per_donor + " SELECT COUNT(*) AS donors,"
            " COALESCE(SUM(donations >= 2), 0) AS repeat_donors,"
            " COALESCE(SUM(last_on <= ?), 0) AS lapsed FROM per_donor",
            (as_of.isoformat(), cutoff))
        lapsed_rows = self._query(
            per_donor + " SELECT donor_id, last_on, donations FROM per_donor"
            " WHERE last_on <= ? ORDER BY last_on, donor_id LIMIT ?",
            (as_of.isoformat(), cutoff, limit))
        assert summary is not None  # aggregate without GROUP BY always returns a row
        lapsed = tuple(LapsedDonor(str(r["donor_id"]), date.fromisoformat(str(r["last_on"])),
                                   int(r["donations"])) for r in lapsed_rows)
        return RetentionReport(as_of, window, int(summary["donors"]),
                               int(summary["repeat_donors"]), int(summary["lapsed"]), lapsed)

    def turnaround(self, date_from: date, date_to: date) -> TurnaroundReport:
        """Donation-to-release duration for releases in the period.

        Release timing is the first ``donation.released`` audit row
        per donation (there is no released-at column); durations are
        whole seconds and the median/mean stay exact fractions.
        """
        start, end = require_period(date_from, date_to)
        rows = self._query(
            "WITH released AS (SELECT entity_id AS donation_id, MIN(occurred_at) AS released_at"
            " FROM audit_log WHERE action = 'donation.released' AND entity_type = 'donation'"
            " GROUP BY entity_id)"
            " SELECT CAST(ROUND((julianday(r.released_at) - julianday(d.collected_at))"
            " * 86400) AS INTEGER) AS seconds FROM released r"
            " JOIN donations d ON d.donation_id = r.donation_id"
            " WHERE substr(r.released_at, 1, 10) BETWEEN ? AND ? ORDER BY seconds",
            (start, end))
        durations = [int(r["seconds"]) for r in rows]
        if durations and durations[0] < 0:
            reject("a release predates its collection; audit data is inconsistent",
                   "negative_turnaround")
        mean = Fraction(sum(durations), len(durations)) if durations else None
        return TurnaroundReport(len(durations), median_fraction(durations), mean,
                                durations[0] if durations else None,
                                durations[-1] if durations else None)
