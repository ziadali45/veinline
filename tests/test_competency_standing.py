"""Derived standing, matrix counts, renewal chase, authorisation."""

from __future__ import annotations

from datetime import date

from competency_helpers import make_assessment, make_definition, make_staff, make_training
from conftest import refused
from veinline.competency import (
    AssessmentOutcome,
    CompetencyArea,
    StandingStatus,
    authorise,
    build_matrix,
    renewal_report,
    standing_for,
)

MEMBER = make_staff()
DEFINITION = make_definition(validity_months=1)
TRAINED = (make_training(trained_on=date(2026, 1, 10)),)
PASSED = (make_assessment(assessed_on=date(2026, 1, 31)),)  # due 2026-02-28


def test_competent_until_due_date_then_expired() -> None:
    early = standing_for(MEMBER, DEFINITION, TRAINED, PASSED, date(2026, 1, 31), within_days=7)
    assert (early.status, early.renewal_due, early.days_until_due) == (
        StandingStatus.COMPETENT, date(2026, 2, 28), 28)
    on_due = standing_for(MEMBER, DEFINITION, TRAINED, PASSED, date(2026, 2, 28))
    assert (on_due.status, on_due.days_until_due, on_due.is_current) == (
        StandingStatus.DUE_SOON, 0, True)
    lapsed = standing_for(MEMBER, DEFINITION, TRAINED, PASSED, date(2026, 3, 3))
    assert (lapsed.status, lapsed.days_overdue, lapsed.days_until_due) == (
        StandingStatus.EXPIRED, 3, -3)


def test_due_soon_window_boundary() -> None:
    inside = standing_for(MEMBER, DEFINITION, TRAINED, PASSED, date(2026, 2, 21), within_days=7)
    outside = standing_for(MEMBER, DEFINITION, TRAINED, PASSED, date(2026, 2, 20), within_days=7)
    assert (inside.status, outside.status) == (StandingStatus.DUE_SOON, StandingStatus.COMPETENT)
    refused("invalid_within_days",
            lambda: standing_for(MEMBER, DEFINITION, TRAINED, PASSED, date(2026, 2, 1),
                                 within_days=-1))


def test_untrained_awaiting_and_not_yet() -> None:
    assert standing_for(MEMBER, DEFINITION, (), (), date(2026, 2, 1)).status is (
        StandingStatus.UNTRAINED)
    waiting = standing_for(MEMBER, DEFINITION, TRAINED, (), date(2026, 2, 9))
    assert (waiting.status, waiting.days_overdue) == (StandingStatus.AWAITING_ASSESSMENT, 30)
    failed = (make_assessment(assessed_on=date(2026, 2, 1),
                              outcome=AssessmentOutcome.NOT_YET),)
    verdict = standing_for(MEMBER, DEFINITION, TRAINED, failed, date(2026, 2, 11))
    assert (verdict.status, verdict.days_overdue, verdict.renewal_due) == (
        StandingStatus.NOT_YET, 10, None)


def test_future_records_and_same_day_conflict() -> None:
    before = standing_for(MEMBER, DEFINITION, TRAINED, PASSED, date(2026, 1, 30))
    assert before.status is StandingStatus.AWAITING_ASSESSMENT
    clash = (*PASSED, make_assessment("ASM-2", assessed_on=date(2026, 1, 31),
                                      outcome=AssessmentOutcome.NOT_YET))
    assert standing_for(MEMBER, DEFINITION, TRAINED, clash, date(2026, 2, 1)).status is (
        StandingStatus.NOT_YET)
    later_pass = (*clash, make_assessment("ASM-3", assessed_on=date(2026, 2, 5)))
    renewed = standing_for(MEMBER, DEFINITION, TRAINED, later_pass, date(2026, 2, 6),
                           within_days=0)
    assert (renewed.status, renewed.assessment_id, renewed.renewal_due) == (
        StandingStatus.COMPETENT, "ASM-3", date(2026, 3, 5))


def _grid() -> tuple[tuple[object, ...], ...]:
    other = make_staff("STF-2", "nurse-2", full_name="Nina Nurse")
    dispatch = make_definition("COMP-DISP", area=CompetencyArea.DISPATCH,
                               title="Cold-chain packing", validity_months=6)
    trainings = (*TRAINED, make_training("TRN-2", "STF-2", "COMP-DISP",
                                         trained_on=date(2026, 1, 12)))
    return (MEMBER, other), (dispatch, DEFINITION), trainings, PASSED


def test_matrix_counts_and_ordering() -> None:
    staff, definitions, trainings, assessments = _grid()
    matrix = build_matrix(staff, definitions, trainings, assessments,  # type: ignore[arg-type]
                          date(2026, 2, 20), within_days=7)
    assert [row.operator_name for row in matrix.rows] == ["nurse-2", "tech-1"]
    tech = matrix.rows[1]
    assert [cell.competency_id for cell in tech.cells] == ["COMP-DISP", "COMP-TEST"]
    assert (tech.current_count, tech.total_count) == (1, 2)
    assert matrix.counts == {"competent": 1, "due_soon": 0, "expired": 0, "not_yet": 0,
                             "awaiting_assessment": 1, "untrained": 2}
    assert matrix.by_area == {"dispatch": {"current": 0, "total": 2},
                              "testing": {"current": 1, "total": 2}}


def test_renewal_report_chase_order_excludes_untrained() -> None:
    staff, definitions, trainings, assessments = _grid()
    chased = renewal_report(staff, definitions, trainings, assessments,  # type: ignore[arg-type]
                            date(2026, 3, 10), within_days=30)
    assert [(cell.operator_name, cell.status) for cell in chased] == [
        ("tech-1", StandingStatus.EXPIRED), ("nurse-2", StandingStatus.AWAITING_ASSESSMENT)]
    assert chased[0].days_overdue == 10


def test_authorise_requires_every_definition_in_area() -> None:
    second = make_definition("COMP-QC", title="Analyser QC", validity_months=12)
    definitions = (DEFINITION, second)
    partial = authorise(MEMBER, "tech-1", CompetencyArea.TESTING, definitions,
                        trainings=TRAINED, assessments=PASSED, on=date(2026, 2, 10))
    assert (partial.authorised, partial.reason_codes) == (False, ("untrained:COMP-QC",))
    both = (*PASSED, make_assessment("ASM-9", competency_id="COMP-QC",
                                     assessed_on=date(2026, 2, 1)))
    granted = authorise(MEMBER, "tech-1", CompetencyArea.TESTING, definitions,
                        trainings=TRAINED, assessments=both, on=date(2026, 2, 10))
    assert (granted.authorised, granted.reason_codes) == (True, ())
    lapsed = authorise(MEMBER, "tech-1", CompetencyArea.TESTING, definitions,
                       trainings=TRAINED, assessments=both, on=date(2026, 3, 1))
    assert lapsed.reason_codes == ("expired:COMP-TEST",)


def test_authorise_unknown_inactive_and_undefined() -> None:
    unknown = authorise(None, "ghost-1", CompetencyArea.TESTING, (DEFINITION,),
                        trainings=(), assessments=(), on=date(2026, 2, 1))
    assert (unknown.authorised, unknown.reason_codes, unknown.standings) == (
        False, ("unknown_staff",), ())
    inactive = authorise(make_staff(active=False), "tech-1", CompetencyArea.TESTING,
                         (DEFINITION,), trainings=TRAINED, assessments=PASSED, on=date(2026, 2, 1))
    assert inactive.reason_codes == ("staff_inactive",)
    undefined = authorise(MEMBER, "tech-1", CompetencyArea.CLINICAL, (DEFINITION,),
                          trainings=(), assessments=(), on=date(2026, 2, 1))
    assert undefined.reason_codes == ("no_competency_defined",)
