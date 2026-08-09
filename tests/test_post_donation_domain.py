"""Post-donation domain: risk windows, disposition matrix, deferral."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import refused
from veinline import post_donation as pd

DONATED = date(2027, 1, 4)  # a Monday


def report(category: pd.PdiCategory = pd.PdiCategory.ILLNESS,
           onset_days: int = 3, **changes: object) -> pd.PdiReport:
    values: dict[str, object] = {
        "report_id": "PDI-1", "donor_id": "D-1", "donation_id": "DON-1",
        "donated_on": DONATED,
        "reported_at": datetime(2027, 6, 1, 9, 0, tzinfo=timezone.utc),
        "onset_on": DONATED + timedelta(days=onset_days),
        "category": category, "details": "fever and sore throat",
        "channel": pd.ReporterChannel.PHONE}
    values.update(changes)
    return pd.PdiReport(**values)  # type: ignore[arg-type]


def unit(state: pd.ComponentState, unit_id: str = "U-1") -> pd.AffectedComponent:
    hospital = "H-1" if state in (pd.ComponentState.ISSUED,
                                  pd.ComponentState.TRANSFUSED) else ""
    return pd.AffectedComponent(unit_id, state, hospital)


WINDOWS = {
    pd.PdiCategory.ILLNESS: 14, pd.PdiCategory.MEDICATION_STARTED: 7,
    pd.PdiCategory.RISK_BEHAVIOUR: 90, pd.PdiCategory.TRAVEL: 28,
    pd.PdiCategory.VACCINATION: 28,
    pd.PdiCategory.POSITIVE_TEST_ELSEWHERE: 90, pd.PdiCategory.OTHER: 14,
}


def test_window_boundary_is_exact_for_every_category() -> None:
    for category, window in WINDOWS.items():
        assert category.window_days == window
        assert report(category, window).within_window
        assert report(category, window).onset_days_after_donation == window
        assert not report(category, window + 1).within_window
        assert report(category, -1).within_window


def test_report_validation_refusals() -> None:
    refused("pdi_onset_after_report",
            lambda: pd.validate_report(report(onset_days=200)))
    refused("pdi_donation_after_report", lambda: pd.validate_report(
        report(donated_on=date(2027, 6, 2), onset_on=date(2027, 6, 1))))
    refused("blank_details", lambda: pd.validate_report(report(details="  ")))
    refused("invalid_report_id",
            lambda: pd.validate_report(report(report_id="bad id!")))
    refused("naive_datetime", lambda: pd.validate_report(
        report(reported_at=datetime(2027, 6, 1, 9, 0))))
    cleaned = pd.validate_report(report(details="  fever  ", notes=" x "))
    assert cleaned.details == "fever" and cleaned.notes == "x"


@pytest.mark.parametrize("category", list(pd.PdiCategory))
def test_category_values_round_trip(category: pd.PdiCategory) -> None:
    assert pd.PdiCategory.parse(category.value) is category
