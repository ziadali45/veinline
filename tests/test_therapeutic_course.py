"""Course schedules, session replacement cover, and progress counting."""

from __future__ import annotations

from datetime import date, datetime, timezone
from fractions import Fraction

from conftest import NOW, refused
from therapeutic_helpers import PATIENT, make_course, make_patient, make_session
from veinline import therapeutic as th

PLASMA = th.TherapeuticProcedure.PLASMA_EXCHANGE


def test_course_schedule_and_prescription() -> None:
    course = th.validate_course(make_course(), PATIENT)
    assert th.planned_dates(course) == (date(2026, 12, 28), date(2026, 12, 30),
                                        date(2027, 1, 1), date(2027, 1, 3), date(2027, 1, 5))
    plan = th.prescription_for(course, PATIENT)
    assert plan.exact_ml == Fraction(4410) and plan.target_ml == 4410  # 1.5 plasma volumes
    need = th.requirement_for(course, PATIENT)
    assert (need.kind, need.units, need.supplied_ml) == (th.ReplacementKind.ALBUMIN, 9, 4500)


def test_course_validation_refusals() -> None:
    for changes, code in [({"planned_sessions": 0}, "planned_sessions_out_of_range"),
                          ({"planned_sessions": 31}, "planned_sessions_out_of_range"),
                          ({"interval_days": 0}, "interval_days_out_of_range"),
                          ({"replacement_kind": th.ReplacementKind.RED_CELLS},
                           "replacement_not_applicable"),
                          ({"created_by": ""}, "blank_created_by")]:
        refused(code, lambda changes=changes: th.validate_course(make_course(**changes)))
    refused("plasma_volumes_out_of_range",
            lambda: th.validate_course(make_course(plasma_volumes=Fraction(3)), PATIENT))
    refused("course_patient_mismatch",
            lambda: th.prescription_for(make_course(), make_patient("TP-2")))


def test_session_validation_and_replacement_cover() -> None:
    session = th.validate_session(make_session())
    th.check_session_replacement(session, PLASMA)  # 9 x 500ml covers 4410ml
    refused("replacement_shortfall", lambda: th.check_session_replacement(
        make_session(replacement_units=8), PLASMA))
    refused("replacement_not_applicable", lambda: th.check_session_replacement(
        make_session(replacement_kind=th.ReplacementKind.PLASMA,
                     replacement_units=18), th.TherapeuticProcedure.LEUKODEPLETION))
    # A stopped session may have given less, but must say why it stopped.
    stopped = make_session(outcome=th.SessionOutcome.STOPPED, replacement_units=2,
                           processed_ml=2000, notes="hypotension, session abandoned")
    th.check_session_replacement(th.validate_session(stopped), PLASMA)
    refused("outcome_notes_required", lambda: th.validate_session(
        make_session(outcome=th.SessionOutcome.STOPPED)))
    refused("processed_ml_out_of_range",
            lambda: th.validate_session(make_session(processed_ml=0)))
    none_kind = make_session(replacement_kind=th.ReplacementKind.NONE, replacement_units=1)
    refused("replacement_units_given", lambda: th.check_session_replacement(
        none_kind, th.TherapeuticProcedure.PHOTOPHERESIS))


def test_adverse_event_validation() -> None:
    event = th.AdverseEvent("ADV-1", "THS-1", th.AdverseKind.CITRATE_TOXICITY,
                            th.Severity.MODERATE, NOW, "calcium gluconate given",
                            recorded_by="nurse-1")
    assert th.validate_adverse_event(event) == event
    refused("blank_action_taken", lambda: th.validate_adverse_event(
        th.AdverseEvent("ADV-2", "THS-1", th.AdverseKind.FEVER, th.Severity.MILD,
                        NOW, " ", recorded_by="nurse-1")))


def test_course_progress_counts_only_completed() -> None:
    course = make_course(planned_sessions=3)
    fresh = th.course_progress(course, ())
    assert (fresh.remaining_sessions, fresh.next_due_on) == (3, date(2026, 12, 28))
    done = make_session()
    stopped = make_session("THS-2", sequence=2, outcome=th.SessionOutcome.STOPPED,
                           performed_at=datetime(2026, 12, 31, 10, tzinfo=timezone.utc),
                           notes="access lost")
    progress = th.course_progress(course, (done, stopped), adverse_events=1)
    assert (progress.completed_sessions, progress.stopped_sessions,
            progress.remaining_sessions) == (1, 1, 2)
    # Next due follows the last performed session plus the interval.
    assert progress.next_due_on == date(2027, 1, 2) and progress.adverse_events == 1
    finished = th.course_progress(make_course(planned_sessions=1), (done,))
    assert finished.remaining_sessions == 0 and finished.next_due_on is None
    cancelled = th.course_progress(
        make_course(status=th.CourseStatus.CANCELLED), (done,))
    assert cancelled.next_due_on is None
