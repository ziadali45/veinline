"""Seeded reporting queries: exact grouped counts, no approximations."""

from __future__ import annotations

from datetime import date, datetime, timezone
from fractions import Fraction
from pathlib import Path

import pytest

from conftest import ACTOR, refused, seed_donation, seed_unit
from veinline.blood import BloodGroup, ComponentType
from veinline.donations import DonationType
from veinline.forecasting import ForecastMethod
from veinline.reporting_store import PeriodGranularity, ReportingStore
from veinline.store import Store
from veinline.timeutil import format_datetime

FROM, TO = date(2026, 12, 1), date(2026, 12, 31)


def at(day: int, hour: int = 10) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)


def seed_session(store: Store, session_id: str, site: str, day: int) -> None:
    store.execute(
        "INSERT INTO collection_sessions (session_id, site_name, session_date, starts_at,"
        " ends_at, capacity) VALUES (?, ?, ?, ?, ?, 20)",
        (session_id, site, f"2026-12-{day:02d}", format_datetime(at(day, 9)),
         format_datetime(at(day, 17))))


def seed_issue(store: Store, suffix: str, unit_id: str, *, hospital: str = "H-1",
               issued_day: int = 10) -> None:
    """One issued unit with its full order/allocation/issue chain."""
    if not store.exists("SELECT 1 FROM hospitals WHERE hospital_id = ?", (hospital,)):
        store.execute("INSERT INTO hospitals (hospital_id, name) VALUES (?, ?)",
                      (hospital, f"Hospital {hospital}"))
    order, line, allocation, issue = (f"ORD-{suffix}", f"LINE-{suffix}",
                                      f"AL-{suffix}", f"ISS-{suffix}")
    placed, required = format_datetime(at(issued_day, 8)), format_datetime(at(issued_day, 20))
    inserts: list[tuple[str, tuple[object, ...]]] = [
        ("INSERT INTO hospital_orders (order_id, hospital_id, urgency, placed_at, required_by,"
         " placed_by) VALUES (?, ?, 'routine', ?, ?, ?)",
         (order, hospital, placed, required, ACTOR)),
        ("INSERT INTO order_lines (line_id, order_id, component_type, patient_group, patient_ref,"
         " quantity, required_by) VALUES (?, ?, 'red_cells', 'O-', 'PAT-1', 1, ?)",
         (line, order, required)),
        ("INSERT INTO allocations (allocation_id, line_id, order_id, unit_id, exact_group,"
         " allocated_at, reservation_expires_at, allocated_by) VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
         (allocation, line, order, unit_id, placed, required, ACTOR)),
        ("INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
         " VALUES (?, ?, ?, ?, ?)",
         (issue, order, hospital, format_datetime(at(issued_day)), ACTOR)),
        ("INSERT INTO issue_units (issue_id, allocation_id, unit_id, line_id)"
         " VALUES (?, ?, ?, ?)", (issue, allocation, unit_id, line)),
    ]
    for sql, params in inserts:
        store.execute(sql, params)


def audit(store: Store, action: str, unit_id: str, day: int) -> None:
    store.audit(ACTOR, action, "component_unit", unit_id, "seeded")
    store.execute("UPDATE audit_log SET occurred_at = ? WHERE audit_id ="
                  " (SELECT MAX(audit_id) FROM audit_log)", (format_datetime(at(day)),))


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_session(store, "SES-1", "North Hall", 2)
    seed_donation(store, "DON-1", donor_id="D-1", collected_at=at(2))
    seed_donation(store, "DON-2", donor_id="D-1", collected_at=at(2, 11))
    seed_donation(store, "DON-3", donor_id="D-2", blood_group="A+",
                  donation_type="platelet_apheresis", volume_ml=300, collected_at=at(3))
    seed_donation(store, "DON-OLD", donor_id="D-3", collected_at=datetime(
        2026, 11, 30, 10, tzinfo=timezone.utc))
    store.execute("UPDATE donations SET session_id = 'SES-1'"
                  " WHERE donation_id IN ('DON-1', 'DON-2')")
    for unit_id, group in (("U-1", "O-"), ("U-2", "O-"), ("U-3", "A+")):
        seed_unit(store, unit_id, "DON-1", blood_group=group, status="issued")
    seed_issue(store, "1", "U-1")
    seed_issue(store, "2", "U-2")
    seed_issue(store, "3", "U-3", hospital="H-2", issued_day=11)
    seed_unit(store, "U-EXP", "DON-1", status="expired")
    seed_unit(store, "U-DISC", "DON-1", status="discarded")
    seed_unit(store, "U-PLT", "DON-3", component_type="platelets", blood_group="A+",
              status="expired")
    audit(store, "inventory.expire", "U-EXP", 12)
    audit(store, "component.discard", "U-DISC", 12)
    audit(store, "component.expire", "U-PLT", 13)
    audit(store, "component.expire", "U-PLT", 13)  # duplicate event must not double-count
    return store


def test_collections_by_day_site_and_type(seeded: Store) -> None:
    rows = ReportingStore(seeded).collections(FROM, TO)
    assert [(r.period, r.site, r.donation_type, r.donations, r.donors, r.volume_ml)
            for r in rows] == [
        ("2026-12-02", "North Hall", DonationType.WHOLE_BLOOD, 2, 1, 900),
        ("2026-12-03", "(no session)", DonationType.PLATELET_APHERESIS, 1, 1, 300)]
    monthly = ReportingStore(seeded).collections(FROM, TO, granularity=PeriodGranularity.MONTH)
    assert [r.period for r in monthly] == ["2026-12", "2026-12"]
    weekly = ReportingStore(seeded).collections(FROM, TO, granularity=PeriodGranularity.WEEK)
    assert all(r.period.startswith("2026-W") for r in weekly)
    assert PeriodGranularity.parse("week") is PeriodGranularity.WEEK


def test_issues_by_hospital_component_group(seeded: Store) -> None:
    rows = ReportingStore(seeded).issues(FROM, TO)
    assert [(r.hospital_id, r.hospital_name, r.component_type, r.blood_group, r.issue_notes,
             r.units) for r in rows] == [
        ("H-1", "Hospital H-1", ComponentType.RED_CELLS, BloodGroup.O_NEG, 2, 2),
        ("H-2", "Hospital H-2", ComponentType.RED_CELLS, BloodGroup.A_POS, 1, 1)]
    assert ReportingStore(seeded).issues(date(2026, 12, 11), TO)[0].hospital_id == "H-2"


def test_wastage_exact_rates(seeded: Store) -> None:
    rows = ReportingStore(seeded).wastage(FROM, TO)
    by_cell = {(r.component_type, r.blood_group): r for r in rows}
    red_o = by_cell[(ComponentType.RED_CELLS, BloodGroup.O_NEG)]
    assert (red_o.issued, red_o.expired, red_o.discarded, red_o.rate) == (2, 1, 1, Fraction(1, 2))
    plt_a = by_cell[(ComponentType.PLATELETS, BloodGroup.A_POS)]
    assert (plt_a.issued, plt_a.expired, plt_a.rate) == (0, 1, Fraction(1))
    assert by_cell[(ComponentType.RED_CELLS, BloodGroup.A_POS)].rate == Fraction(0)


def test_collection_balance_by_group(seeded: Store) -> None:
    rows = ReportingStore(seeded).collection_balance(FROM, TO)
    by_group = {r.blood_group: r for r in rows}
    assert (by_group[BloodGroup.O_NEG].collected_donations,
            by_group[BloodGroup.O_NEG].issued_units) == (2, 2)
    assert by_group[BloodGroup.O_NEG].balance.ratio == Fraction(1)
    assert by_group[BloodGroup.A_POS].balance.net == 0


def test_retention_repeat_rate_and_lapsed(seeded: Store) -> None:
    report = ReportingStore(seeded).retention(as_of=date(2026, 12, 31), lapsed_days=29)
    assert (report.total_donors, report.repeat_donors, report.repeat_rate) == (3, 1, Fraction(1, 3))
    assert report.lapsed_count == 2
    assert [(d.donor_id, d.last_donation_on, d.donations) for d in report.lapsed] == [
        ("D-3", date(2026, 11, 30), 1), ("D-1", date(2026, 12, 2), 2)]
    capped = ReportingStore(seeded).retention(as_of=date(2026, 12, 31), lapsed_days=29, limit=1)
    assert [d.donor_id for d in capped.lapsed] == ["D-3"] and capped.lapsed_count == 2
    early = ReportingStore(seeded).retention(as_of=date(2026, 12, 2), lapsed_days=365)
    assert (early.total_donors, early.repeat_rate, early.lapsed_count) == (2, Fraction(1, 2), 0)
    refused("lapsed_days_out_of_range", lambda: ReportingStore(seeded).retention(
        as_of=TO, lapsed_days=0))


def release_audit(store: Store, donation_id: str, released: datetime) -> None:
    store.execute(
        "INSERT INTO audit_log (occurred_at, actor, action, entity_type, entity_id, detail)"
        " VALUES (?, ?, 'donation.released', 'donation', ?, 'panel_complete')",
        (format_datetime(released), ACTOR, donation_id))


def test_turnaround_median_exact(seeded: Store) -> None:
    release_audit(seeded, "DON-1", at(4))       # collected Dec 2 10:00 -> 48h
    release_audit(seeded, "DON-3", at(4, 22))   # collected Dec 3 10:00 -> 36h
    release_audit(seeded, "DON-1", at(6))       # later repeat ignored, first release wins
    report = ReportingStore(seeded).turnaround(FROM, TO)
    assert report.releases == 2
    assert report.median_seconds == Fraction(151_200)  # mean of 36h and 48h, in seconds
    assert report.mean_seconds == Fraction(151_200)
    assert (report.fastest_seconds, report.slowest_seconds) == (129_600, 172_800)
    empty = ReportingStore(seeded).turnaround(date(2027, 1, 1), date(2027, 1, 31))
    assert (empty.releases, empty.median_seconds, empty.fastest_seconds) == (0, None, None)


def test_turnaround_rejects_release_before_collection(seeded: Store) -> None:
    release_audit(seeded, "DON-2", at(1))
    refused("negative_turnaround", lambda: ReportingStore(seeded).turnaround(FROM, TO))


def test_cover_report_cells_flags_and_exact_forecast(seeded: Store) -> None:
    for unit_id in ("U-A1", "U-A2", "U-A3"):
        seed_unit(seeded, unit_id, "DON-1", status="available")
    seeded.execute("INSERT INTO stock_targets VALUES ('red_cells', 'O-', 5)")
    seeded.execute("INSERT INTO stock_targets VALUES ('plasma', 'A+', 2)")
    rows = ReportingStore(seeded).cover_report(now=at(15), history_days=7)
    by_cell = {(r.component_type, r.blood_group): r for r in rows}
    red_o = by_cell[(ComponentType.RED_CELLS, BloodGroup.O_NEG)]
    assert (red_o.available, red_o.target, red_o.history_units) == (3, 5, 2)
    assert red_o.forecast_daily == Fraction(2, 7)
    assert (red_o.horizon_demand_units, red_o.cover) == (2, Fraction(21, 2))
    assert (red_o.desired_units, red_o.reorder_units) == (5, 2)
    assert red_o.below_target and not red_o.forecast_shortage and red_o.flagged
    red_a = by_cell[(ComponentType.RED_CELLS, BloodGroup.A_POS)]
    assert red_a.forecast_daily == Fraction(1, 7) and red_a.forecast_shortage
    assert not red_a.below_target and red_a.cover == Fraction(0)
    plasma_a = by_cell[(ComponentType.PLASMA, BloodGroup.A_POS)]
    assert plasma_a.forecast_daily == Fraction(0) and plasma_a.cover is None
    assert plasma_a.below_target and plasma_a.reorder_units == 2


def test_demand_series_zero_filled_complete_days(seeded: Store) -> None:
    demand = ReportingStore(seeded).demand_series(
        ComponentType.RED_CELLS, BloodGroup.O_NEG, now=at(15), history_days=7)
    assert demand.points[0].day.isoformat() == "2026-12-08"
    assert [p.units for p in demand.points] == [0, 0, 2, 0, 0, 0, 0]
    assert demand.total_units == 2 and demand.mean_daily == Fraction(2, 7)
    refused("history_days_out_of_range", lambda: ReportingStore(seeded).demand_series(
        ComponentType.RED_CELLS, BloodGroup.O_NEG, now=at(15), history_days=0))


def test_cover_exponential_and_parameter_validation(seeded: Store, tmp_path: Path) -> None:
    rows = ReportingStore(seeded).cover_report(
        now=at(12), history_days=3, method=ForecastMethod.EXPONENTIAL, alpha=Fraction(1))
    red_o = next(r for r in rows if r.blood_group is BloodGroup.O_NEG)
    assert red_o.forecast_daily == Fraction(0)  # alpha 1: yesterday (Dec 11) had no O- issue
    with Store(tmp_path / "empty.db") as empty:
        refused("bad_alpha", lambda: ReportingStore(empty).cover_report(
            now=at(12), method=ForecastMethod.EXPONENTIAL, alpha=Fraction(2)))
        refused("horizon_days_out_of_range", lambda: ReportingStore(empty).cover_report(
            now=at(12), horizon_days=0))
        assert ReportingStore(empty).cover_report(now=at(12)) == ()


def test_period_validation(seeded: Store) -> None:
    reports = ReportingStore(seeded)
    refused("bad_report_range", lambda: reports.collections(TO, FROM))
    refused("report_range_too_long", lambda: reports.issues(date(2000, 1, 1), TO))
    assert reports.collections(date(2027, 1, 1), date(2027, 1, 31)) == ()


def test_reports_do_not_mutate(seeded: Store, tmp_path: Path) -> None:
    before = seeded.scalar("SELECT COUNT(*) FROM audit_log")
    reports = ReportingStore(seeded)
    reports.collections(FROM, TO)
    reports.issues(FROM, TO)
    reports.wastage(FROM, TO)
    reports.collection_balance(FROM, TO)
    assert seeded.scalar("SELECT COUNT(*) FROM audit_log") == before
    assert tmp_path  # fixture parity with CLI tests; no files written by reports
