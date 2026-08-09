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

def test_onset_before_donation_always_triggers() -> None:
    judged = pd.assess(report(pd.PdiCategory.MEDICATION_STARTED, -30),
                       (unit(pd.ComponentState.IN_STOCK),))
    assert judged.triggered
    assert judged.reason_codes == ("within_risk_window", "onset_before_donation")
    assert judged.dispositions[0].disposition is pd.Disposition.QUARANTINE


def test_disposition_matrix_inside_window() -> None:
    judged = pd.assess(report(), tuple(
        unit(state, f"U-{index}")
        for index, state in enumerate(pd.ComponentState)))
    assert [item.disposition for item in judged.dispositions] == [
        pd.Disposition.QUARANTINE, pd.Disposition.HOSPITAL_RECALL_NOTICE,
        pd.Disposition.RECIPIENT_LOOKBACK_REFERRAL, pd.Disposition.NO_ACTION,
        pd.Disposition.NO_ACTION]
    assert [item.reason for item in judged.dispositions] == [
        "within_illness_window", "within_illness_window",
        "within_illness_window", "already_terminal", "already_terminal"]
    assert judged.needs_action and judged.has_transfused
    assert judged.count(pd.Disposition.NO_ACTION) == 2
    assert judged.count(pd.Disposition.QUARANTINE) == 1
    assert judged.window_days == 14 and judged.onset_days_after_donation == 3


def test_outside_window_every_state_is_no_action() -> None:
    judged = pd.assess(report(onset_days=15), tuple(
        unit(state, f"U-{index}")
        for index, state in enumerate(pd.ComponentState)))
    assert not judged.triggered and not judged.needs_action
    assert not judged.has_transfused
    assert {item.disposition for item in judged.dispositions} == {
        pd.Disposition.NO_ACTION}
    assert {item.reason for item in judged.dispositions} == {"outside_risk_window"}
    empty = pd.assess(report(onset_days=15), ())
    assert empty.reason_codes == ("outside_risk_window",
                                  "no_components_from_donation")


def test_deferral_recommendation_per_category() -> None:
    permanent = pd.deferral_recommendation(
        report(pd.PdiCategory.POSITIVE_TEST_ELSEWHERE, 40))
    assert permanent.kind is pd.DeferralKind.PERMANENT
    assert permanent.days is None and permanent.until is None
    assert permanent.reason == "positive_test_elsewhere"
    travel = pd.deferral_recommendation(report(pd.PdiCategory.TRAVEL, 60))
    assert travel.kind is pd.DeferralKind.TEMPORARY and travel.days == 28
    assert travel.until == DONATED + timedelta(days=88)
    assert travel.reason == "travel"
    other_out = pd.deferral_recommendation(report(pd.PdiCategory.OTHER, 15))
    assert other_out.kind is pd.DeferralKind.NONE and other_out.until is None
    assert other_out.reason == "outside_window"
    other_in = pd.deferral_recommendation(report(pd.PdiCategory.OTHER, 2))
    assert other_in.kind is pd.DeferralKind.TEMPORARY and other_in.days == 14
    assert other_in.until == DONATED + timedelta(days=16)
    for category in pd.PdiCategory:
        assert pd.assess(report(category), ()).deferral.kind is \
            pd.deferral_recommendation(report(category)).kind


def test_component_input_refusals() -> None:
    refused("pdi_hospital_required", lambda: pd.assess(
        report(), (pd.AffectedComponent("U-1", pd.ComponentState.ISSUED),)))
    refused("pdi_hospital_required", lambda: pd.assess(
        report(), (pd.AffectedComponent("U-1", pd.ComponentState.TRANSFUSED, " "),)))
    refused("pdi_duplicate_unit", lambda: pd.assess(report(), (
        unit(pd.ComponentState.IN_STOCK), unit(pd.ComponentState.EXPIRED))))
    refused("invalid_unit_id", lambda: pd.assess(
        report(), (pd.AffectedComponent("bad id", pd.ComponentState.IN_STOCK),)))
