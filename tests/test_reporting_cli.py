"""Report CLI: exact JSON fractions and the 0/1/2 exit contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import cli_json, cli_text, seed_donation, seed_unit
from test_reporting_store import at, audit, release_audit, seed_issue
from veinline.store import Store


@pytest.fixture()
def report_db(db: Path) -> Path:
    with Store(db) as store:
        seed_donation(store, "DON-1", donor_id="D-1", collected_at=at(2))
        seed_donation(store, "DON-2", donor_id="D-1", collected_at=at(2, 11))
        for unit_id in ("U-1", "U-2"):
            seed_unit(store, unit_id, "DON-1", status="issued")
            seed_issue(store, unit_id[-1], unit_id)
        seed_unit(store, "U-EXP", "DON-1", status="expired")
        audit(store, "inventory.expire", "U-EXP", 12)
        seed_unit(store, "U-A1", "DON-1", status="available")
        store.execute("INSERT INTO stock_targets VALUES ('red_cells', 'O-', 5)")
        release_audit(store, "DON-1", at(4))
    return db


def test_period_reports_exact_json(report_db: Path) -> None:
    collections = cli_json(report_db, 0, "report", "collections",
                           "--from", "2026-12-01", "--to", "2026-12-31")
    assert collections["total_donations"] == 2 and collections["total_volume_ml"] == 900
    balance = collections["balance"]
    assert isinstance(balance, list) and balance[0]["collected_per_issued"] == {
        "fraction": "1", "numerator": 1, "denominator": 1}
    issues = cli_json(report_db, 0, "report", "issues",
                      "--from", "2026-12-01", "--to", "2026-12-31")
    assert issues["total_units"] == 2
    wastage = cli_json(report_db, 0, "report", "wastage",
                       "--from", "2026-12-01", "--to", "2026-12-31")
    rows = wastage["wastage"]
    assert isinstance(rows, list) and rows[0]["wastage_rate"] == {
        "fraction": "1/3", "numerator": 1, "denominator": 3}
    text = cli_text(report_db, 0, "report", "wastage",
                    "--from", "2026-12-01", "--to", "2026-12-31")
    assert "wastage_rate 1/3" in text


def test_retention_and_turnaround_commands(report_db: Path) -> None:
    retention = cli_json(report_db, 0, "report", "retention",
                         "--as-of", "2026-12-31", "--lapsed-days", "29")
    assert retention["total_donors"] == 1 and retention["repeat_rate"] == {
        "fraction": "1", "numerator": 1, "denominator": 1}
    assert retention["lapsed_count"] == 1
    turnaround = cli_json(report_db, 0, "report", "turnaround",
                          "--from", "2026-12-01", "--to", "2026-12-31")
    assert turnaround["releases"] == 1
    assert turnaround["median_hours"] == {"fraction": "48", "numerator": 48, "denominator": 1}
    assert "median_hours 48" in cli_text(report_db, 0, "report", "turnaround",
                                         "--from", "2026-12-01", "--to", "2026-12-31")


def test_cover_and_forecast_flagged_exit_1_with_payload(report_db: Path) -> None:
    cover = cli_json(report_db, 1, "report", "cover", "--now", "2026-12-15T10:00",
                     "--history-days", "7")
    assert cover["flagged_cells"] == 1
    cells = cover["cells"]
    assert isinstance(cells, list) and cells[0]["forecast_daily"] == {
        "fraction": "2/7", "numerator": 2, "denominator": 7}
    assert cells[0]["below_target"] is True and cells[0]["reorder_units"] == 4
    forecast = cli_json(report_db, 1, "report", "forecast", "--now", "2026-12-15T10:00",
                        "--history-days", "7", "--component-type", "red_cells",
                        "--blood-group", "O-")
    series = forecast["demand_series"]
    assert isinstance(series, list) and [p["units"] for p in series] == [0, 0, 2, 0, 0, 0, 0]
    text = cli_text(report_db, 1, "report", "cover", "--now", "2026-12-15T10:00",
                    "--history-days", "7")
    assert "forecast_daily 2/7" in text and "below_target" in text


def test_cover_healthy_exit_0(report_db: Path) -> None:
    with Store(report_db) as store:
        store.execute("UPDATE stock_targets SET target_units = 1")
        for unit_id in ("U-A2", "U-A3", "U-A4"):
            seed_unit(store, unit_id, "DON-1", status="available")
    cover = cli_json(report_db, 0, "report", "cover", "--now", "2026-12-15T10:00",
                     "--history-days", "7", "--method", "exponential", "--alpha", "1/2")
    assert cover["flagged_cells"] == 0


def test_unusable_inputs_exit_2(report_db: Path) -> None:
    bad_range = cli_json(report_db, 2, "report", "collections",
                         "--from", "2026-12-31", "--to", "2026-12-01")
    assert bad_range["error"] == "bad_report_range"
    bad_alpha = cli_json(report_db, 2, "report", "forecast", "--alpha", "soon")
    assert bad_alpha["error"] == "bad_alpha"
    incomplete = cli_json(report_db, 2, "report", "forecast", "--component-type", "red_cells")
    assert incomplete["error"] == "incomplete_cell"
    unknown = cli_json(report_db, 2, "report", "cover", "--method", "arima")
    assert unknown["error"] == "unknown_forecast_method"
    bad_date = cli_json(report_db, 2, "report", "issues",
                        "--from", "December", "--to", "2026-12-31")
    assert bad_date["error"] == "bad_date"
