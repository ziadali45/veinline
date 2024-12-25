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
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.blood import BloodGroup, ComponentType
from veinline.donations import DonationType
from veinline.failures import reject
from veinline.forecasting import (
    CollectionBalance,
    DemandSeries,
    ForecastMethod,
    collection_balance,
    daily_forecast,
    days_of_cover,
    horizon_demand,
    median_fraction,
    reorder_suggestion,
    wastage_rate,
    zero_filled,
)
from veinline.repository import Repository
from veinline.timeutil import format_datetime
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

    def demand_series(self, component_type: ComponentType, blood_group: BloodGroup, *,
                      now: datetime, history_days: int = 28) -> DemandSeries:
        """Zero-filled daily issued units over complete past days.

        The window ends yesterday: today's partial demand would drag
        every forecast down each morning and up each evening.
        """
        start, span = _history_window(now, history_days)
        rows = self._query(
            "SELECT substr(i.issued_at, 1, 10) AS day, COUNT(*) AS units FROM issues i"
            " JOIN issue_units iu ON iu.issue_id = i.issue_id"
            " JOIN component_units u ON u.unit_id = iu.unit_id"
            " WHERE u.component_type = ? AND u.blood_group = ?"
            " AND substr(i.issued_at, 1, 10) BETWEEN ? AND ? GROUP BY day",
            (component_type.value, blood_group.value, start.isoformat(),
             (start + timedelta(days=span - 1)).isoformat()))
        issued = {date.fromisoformat(str(r["day"])): int(r["units"]) for r in rows}
        return DemandSeries(component_type, blood_group, zero_filled(start, span, issued))

    def cover_report(self, *, now: datetime, history_days: int = 28, horizon_days: int = 7,
                     method: ForecastMethod = ForecastMethod.MOVING_AVERAGE, window: int = 7,
                     alpha: Fraction = Fraction(3, 10), lead_days: int = 2,
                     cover_days: int = 5) -> tuple[CoverRow, ...]:
        """Available vs target vs forecast for every managed cell.

        Cells are the union of targeted, stocked, and recently-issued
        cells, so a cell with demand but no target still flags its
        forecast shortage instead of vanishing from the report.
        Three grouped queries feed the whole grid; no per-cell SQL.
        """
        start, span = _history_window(now, history_days)
        # Validate forecast parameters even when no cell exists yet.
        daily_forecast(zero_filled(start, span, {}), method, window=window, alpha=alpha)
        horizon_demand(Fraction(0), horizon_days)
        reorder_suggestion(0, 0, Fraction(0), lead_days=lead_days, cover_days=cover_days)
        targets = {(ComponentType.parse(str(r["component_type"])),
                    BloodGroup.parse(str(r["blood_group"]))): int(r["target_units"])
                   for r in self._query("SELECT component_type, blood_group, target_units"
                                        " FROM stock_targets")}
        available = {(ComponentType.parse(str(r["component_type"])),
                      BloodGroup.parse(str(r["blood_group"]))): int(r["units"])
                     for r in self._query(
                         "SELECT component_type, blood_group, COUNT(*) AS units"
                         " FROM component_units WHERE status = 'available' AND expires_at > ?"
                         " GROUP BY component_type, blood_group", (format_datetime(now),))}
        demand: dict[tuple[ComponentType, BloodGroup], dict[date, int]] = {}
        for r in self._query(
                "SELECT u.component_type, u.blood_group, substr(i.issued_at, 1, 10) AS day,"
                " COUNT(*) AS units FROM issues i"
                " JOIN issue_units iu ON iu.issue_id = i.issue_id"
                " JOIN component_units u ON u.unit_id = iu.unit_id"
                " WHERE substr(i.issued_at, 1, 10) BETWEEN ? AND ?"
                " GROUP BY u.component_type, u.blood_group, day",
                (start.isoformat(), (start + timedelta(days=span - 1)).isoformat())):
            cell = (ComponentType.parse(str(r["component_type"])),
                    BloodGroup.parse(str(r["blood_group"])))
            demand.setdefault(cell, {})[date.fromisoformat(str(r["day"]))] = int(r["units"])
        rows: list[CoverRow] = []
        for cell in sorted(set(targets) | set(available) | set(demand),
                           key=lambda c: (c[0].value, c[1].value)):
            points = zero_filled(start, span, demand.get(cell, {}))
            forecast = daily_forecast(points, method, window=window, alpha=alpha)
            shelf, target = available.get(cell, 0), targets.get(cell, 0)
            reorder = reorder_suggestion(shelf, target, forecast,
                                         lead_days=lead_days, cover_days=cover_days)
            rows.append(CoverRow(cell[0], cell[1], shelf, target,
                                 sum(p.units for p in points), forecast,
                                 horizon_demand(forecast, horizon_days),
                                 days_of_cover(shelf, forecast),
                                 reorder.desired_units, reorder.suggested_units))
        return tuple(rows)


def _history_window(now: datetime, history_days: int) -> tuple[date, int]:
    span = require_int_range(history_days, "history_days", minimum=1, maximum=366)
    return now.date() - timedelta(days=span), span
