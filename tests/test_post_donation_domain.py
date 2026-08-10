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


def at(day: int, hour: int = 9) -> datetime:
    return datetime(2027, 1, day, hour, tzinfo=timezone.utc)


def test_lifecycle_moves_one_stage_at_a_time() -> None:
    case = report(onset_days=0, reported_at=at(4))
    triaged = pd.transition(case, pd.CaseStatus.TRIAGED, at=at(5))
    assert triaged.status is pd.CaseStatus.TRIAGED and triaged.triaged_at == at(5)
    actioned = pd.transition(triaged, pd.CaseStatus.ACTIONED, at=at(5, 12))
    closed = pd.transition(actioned, pd.CaseStatus.CLOSED, at=at(6))
    assert closed.closed_at == at(6) and closed.actioned_at == at(5, 12)
    refused("invalid_pdi_transition",
            lambda: pd.transition(case, pd.CaseStatus.ACTIONED, at=at(5)))
    refused("invalid_pdi_transition",
            lambda: pd.transition(closed, pd.CaseStatus.TRIAGED, at=at(7)))
    refused("invalid_pdi_transition",
            lambda: pd.transition(case, pd.CaseStatus.RECEIVED, at=at(5)))
    refused("pdi_stage_before_previous",
            lambda: pd.transition(case, pd.CaseStatus.TRIAGED, at=at(3)))
    refused("pdi_stage_before_previous",
            lambda: pd.transition(triaged, pd.CaseStatus.ACTIONED, at=at(4, 12)))


def test_working_day_arithmetic_skips_weekends() -> None:
    assert pd.add_working_days(date(2027, 1, 4), 1) == date(2027, 1, 5)  # Mon->Tue
    assert pd.add_working_days(date(2027, 1, 8), 1) == date(2027, 1, 11)  # Fri->Mon
    assert pd.add_working_days(date(2027, 1, 9), 1) == date(2027, 1, 11)  # Sat->Mon
    assert pd.add_working_days(date(2027, 1, 10), 1) == date(2027, 1, 11)  # Sun->Mon
    assert pd.add_working_days(date(2027, 1, 8), 3) == date(2027, 1, 13)
    assert pd.add_working_days(date(2027, 1, 8), 0) == date(2027, 1, 8)


def test_sla_triage_deadline_and_breach() -> None:
    case = report(onset_days=0, reported_at=at(8))  # Friday
    judged = pd.assess(case, (unit(pd.ComponentState.IN_STOCK),))
    verdict = pd.sla_verdict(case, judged, as_of=at(11, 23))
    assert verdict.triage_deadline == date(2027, 1, 11)
    assert verdict.hospital_notice_deadline is None
    assert not verdict.breached and verdict.reason_codes == ()
    late = pd.sla_verdict(case, judged, as_of=at(12))
    assert late.triage_breached and late.breached
    assert late.reason_codes == ("triage_sla_breached",)
    triaged = pd.transition(case, pd.CaseStatus.TRIAGED, at=at(11))
    assert not pd.sla_verdict(triaged, judged, as_of=at(20)).breached
    triaged_late = pd.transition(case, pd.CaseStatus.TRIAGED, at=at(12))
    assert pd.sla_verdict(triaged_late, judged, as_of=at(12)).triage_breached
    refused("pdi_as_of_before_report",
            lambda: pd.sla_verdict(case, judged, as_of=at(7)))


def test_sla_hospital_notice_same_day_for_transfused() -> None:
    case = report(onset_days=0, reported_at=at(9))  # Saturday: no weekend grace
    judged = pd.assess(case, (unit(pd.ComponentState.TRANSFUSED),))
    verdict = pd.sla_verdict(case, judged, as_of=at(9, 23))
    assert verdict.hospital_notice_deadline == date(2027, 1, 9)
    assert not verdict.hospital_notice_breached
    assert pd.sla_verdict(case, judged, as_of=at(10)).hospital_notice_breached
    triaged = pd.transition(case, pd.CaseStatus.TRIAGED, at=at(9, 10))
    actioned = pd.transition(triaged, pd.CaseStatus.ACTIONED, at=at(9, 12))
    done = pd.sla_verdict(actioned, judged, as_of=at(20))
    assert not done.breached
    slow = pd.transition(triaged, pd.CaseStatus.ACTIONED, at=at(10))
    breached = pd.sla_verdict(slow, judged, as_of=at(10))
    assert breached.hospital_notice_breached and not breached.triage_breached
    assert breached.reason_codes == ("hospital_notice_sla_breached",)


def test_template_selection_by_outcome() -> None:
    positive = report(pd.PdiCategory.POSITIVE_TEST_ELSEWHERE)
    assert pd.select_template(positive, pd.assess(positive, ())) is \
        pd.LetterTemplate.TEST_RESULT_REFERRAL
    illness = report()
    assert pd.select_template(illness, pd.assess(illness, ())) is \
        pd.LetterTemplate.DEFERRAL
    other_out = report(pd.PdiCategory.OTHER, onset_days=30)
    assert pd.select_template(other_out, pd.assess(other_out, ())) is \
        pd.LetterTemplate.THANK_YOU_NO_ACTION
    other_in = report(pd.PdiCategory.OTHER, onset_days=2)
    assert pd.select_template(other_in, pd.assess(other_in, ())) is \
        pd.LetterTemplate.DEFERRAL


def test_letter_never_carries_patient_or_component_data() -> None:
    case = report(details="secret detail PAT-9")
    judged = pd.assess(case, (unit(pd.ComponentState.TRANSFUSED, "U-77"),
                               unit(pd.ComponentState.ISSUED, "U-78")))
    letter = pd.render_letter(case, judged)
    assert "Dear donor D-1," in letter
    assert "2027-01-04" in letter and "an illness" in letter
    assert "wait until 2027-01-21" in letter
    for leaked in ("PAT-9", "U-77", "U-78", "H-1", "secret detail",
                   "transfused", "hospital"):
        assert leaked not in letter


def test_letter_wording_per_template() -> None:
    positive = report(pd.PdiCategory.POSITIVE_TEST_ELSEWHERE)
    letter = pd.render_letter(positive, pd.assess(positive, ()))
    assert "confirmatory testing" in letter
    assert "do not donate again until we have spoken" in letter
    other_out = report(pd.PdiCategory.OTHER, onset_days=30)
    letter = pd.render_letter(other_out, pd.assess(other_out, ()))
    assert "no action is needed" in letter
    assert "welcome to donate as usual" in letter
    for category in pd.PdiCategory:
        case = report(category)
        assert pd.render_letter(case, pd.assess(case, ())).endswith(
            "Thank you for helping us keep patients safe.\n")


def notification(**changes: object) -> pd.DonorNotification:
    values: dict[str, object] = {
        "notification_id": "N-1", "report_id": "PDI-1", "donor_id": "D-1",
        "template": pd.LetterTemplate.DEFERRAL,
        "channel": pd.NotificationChannel.LETTER,
        "dispatched_on": date(2027, 6, 2)}
    values.update(changes)
    return pd.DonorNotification(**values)  # type: ignore[arg-type]


def test_notification_validation() -> None:
    case = report()
    judged = pd.assess(case, ())
    assert pd.validate_notification(notification(), case, judged).channel is \
        pd.NotificationChannel.LETTER
    refused("pdi_notification_report_mismatch", lambda: pd.validate_notification(
        notification(report_id="PDI-9"), case, judged))
    refused("pdi_notification_donor_mismatch", lambda: pd.validate_notification(
        notification(donor_id="D-9"), case, judged))
    refused("pdi_notification_before_report", lambda: pd.validate_notification(
        notification(dispatched_on=date(2027, 5, 31)), case, judged))
    refused("pdi_notification_template_mismatch", lambda: pd.validate_notification(
        notification(template=pd.LetterTemplate.THANK_YOU_NO_ACTION),
        case, judged))
    refused("invalid_notification_id", lambda: pd.validate_notification(
        notification(notification_id="bad id"), case, judged))
