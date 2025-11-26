"""Domain: breakdown validation, MTBF/MTTR, downtime impact."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import refused
from maintenance_helpers import AT, make_breakdown
from veinline.maintenance import (
    BreakdownSeverity,
    FailureMode,
    breakdowns_overlap,
    downtime_impact,
    reliability,
    validate_breakdown,
)

START = datetime(2026, 12, 24, tzinfo=timezone.utc)
END = START + timedelta(days=1)  # 1440-minute window


def test_breakdown_minutes_are_exact_and_open_counts_to_until() -> None:
    closed = make_breakdown()
    assert (closed.downtime_minutes(END), closed.response_minutes()) == (90, 30)
    assert not closed.is_open
    open_one = make_breakdown(minutes=None, responded_minutes=None)
    assert open_one.is_open and open_one.response_minutes() is None
    assert open_one.downtime_minutes(AT + timedelta(hours=5)) == 300
    assert validate_breakdown(closed).root_cause == "worn bearing"


def test_breakdown_refuses_disordered_or_unexplained_failures() -> None:
    refused("restored_not_after_reported", lambda: validate_breakdown(
        make_breakdown(minutes=0)))
    refused("responded_after_restored", lambda: validate_breakdown(
        make_breakdown(minutes=30, responded_minutes=45)))
    refused("root_cause_required", lambda: validate_breakdown(
        make_breakdown(root_cause=" ")))
    minor = make_breakdown(severity=BreakdownSeverity.MINOR, root_cause="")
    assert validate_breakdown(minor).severity is BreakdownSeverity.MINOR
    refused("response_not_whole_minutes", lambda: validate_breakdown(replace(
        make_breakdown(), responded_at=AT + timedelta(seconds=90))))
    refused("naive_datetime", lambda: validate_breakdown(replace(
        make_breakdown(), reported_at=datetime(2026, 12, 24, 10, 0))))


def test_overlap_only_for_same_asset_intersecting_downtime() -> None:
    first = make_breakdown()
    assert breakdowns_overlap(first, make_breakdown("BRK-2", reported_at=AT + timedelta(hours=1)))
    assert not breakdowns_overlap(first, make_breakdown(
        "BRK-2", reported_at=AT + timedelta(minutes=90)))
    assert not breakdowns_overlap(first, make_breakdown("BRK-2", equipment_id="EQ-2"))
    assert breakdowns_overlap(make_breakdown(minutes=None),
                              make_breakdown("BRK-2", reported_at=AT + timedelta(days=9)))


def test_reliability_exact_fractions_with_open_failure() -> None:
    rows = (make_breakdown(minutes=90),
            make_breakdown("BRK-2", reported_at=AT + timedelta(hours=4), minutes=None),
            make_breakdown("BRK-3", equipment_id="EQ-2",
                           reported_at=AT + timedelta(hours=6), minutes=30))
    figures = reliability(rows, START, END, assets=2)
    # Downtime 90 + (1440-840 open) + 30 = 720 of 2880 capacity.
    assert (figures.failures, figures.open_failures, figures.downtime_minutes) == (3, 1, 720)
    assert figures.mtbf_minutes == Fraction(2160, 3)
    assert figures.mttr_minutes == Fraction(120, 2)  # closed only
    assert figures.availability == Fraction(3, 4)


def test_reliability_no_failures_and_refusals() -> None:
    figures = reliability((), START, END)
    assert figures.mtbf_minutes is None and figures.mttr_minutes is None
    assert figures.availability == 1
    refused("assets_out_of_range", lambda: reliability((), START, END, assets=0))
    refused("window_empty", lambda: reliability((), START, START))
    refused("breakdown_outside_window", lambda: reliability(
        (make_breakdown(reported_at=END),), START, END))
    refused("downtime_exceeds_capacity", lambda: reliability(
        (make_breakdown(minutes=2000),), START, END))


def test_downtime_impact_by_severity_mode_and_cost() -> None:
    rows = (make_breakdown(minutes=90),
            make_breakdown("BRK-2", reported_at=AT + timedelta(hours=4), minutes=30,
                           severity=BreakdownSeverity.CRITICAL, mode=FailureMode.SENSOR))
    impact = downtime_impact(rows, START, END, cost_per_hour_minor=6000)
    assert impact.downtime_minutes == 120
    assert impact.by_severity == {"major": 90, "critical": 30}
    assert impact.by_failure_mode == {"mechanical": 90, "sensor": 30}
    assert impact.lost_capacity == Fraction(120, 1440)
    assert impact.cost_minor == 12000
    refused("cost_out_of_range", lambda: downtime_impact(
        rows, START, END, cost_per_hour_minor=-1))
