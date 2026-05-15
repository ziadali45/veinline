"""Performed exchange sessions: recording, assessment, summary.

A session is judged on measured post-exchange HbS and
haematocrit against its plan's targets, never on processed
volume or units used alone; a missing laboratory result is
stated as pending rather than assumed success. The summary
aggregates one patient's plans and sessions, iron included.
Plans live in ``veinline.exchange`` and inputs in
``veinline.exchange_inputs``; all are re-exported from the
former.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from typing import TYPE_CHECKING

from veinline import validation
from veinline.exchange_inputs import (
    HAEMATOCRIT_BAND,
    IRON_MG_PER_ML_RBC,
    MAX_UNITS,
    PatientRef,
    PlanRef,
    SessionRef,
    fraction_range,
)
from veinline.failures import reject
from veinline.records import Noted, Reasoned, RecordedBy
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_int_range

if TYPE_CHECKING:
    from veinline.exchange import ExchangePlan

class ExchangeOutcome(ParseableEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"


@dataclass(frozen=True)
class ExchangeSession(Noted, PatientRef, PlanRef, SessionRef, RecordedBy):
    """One performed exchange against a plan, on a named machine.

    ``processed_ml`` is the whole blood the machine processed and
    ``units_used`` the donor units actually given; neither proves
    the target was met. Only the measured post-exchange HbS and
    haematocrit do, and either may be missing when the laboratory
    result is still pending -- the assessment says so rather than
    assuming success.
    """

    machine_id: str
    performed_at: datetime
    units_used: int
    processed_ml: int
    post_haematocrit: Fraction | None
    post_hbs: Fraction | None
    outcome: ExchangeOutcome


def validate_session(session: ExchangeSession) -> ExchangeSession:
    require_aware(session.performed_at)
    require_int_range(session.units_used, "units_used", minimum=0, maximum=MAX_UNITS,
                      message=f"units used {session.units_used} implausible")
    require_int_range(session.processed_ml, "processed_ml", minimum=100, maximum=20_000,
                      message=f"processed {session.processed_ml}ml outside 100..20000")
    if session.post_haematocrit is not None:
        fraction_range(session.post_haematocrit, "post_haematocrit",
                        Fraction(1, 10), Fraction(1, 2))
    if session.post_hbs is not None:
        fraction_range(session.post_hbs, "post_hbs", Fraction(1, 100), Fraction(1))
    notes = session.notes.strip()
    if session.outcome is ExchangeOutcome.STOPPED and not notes:
        reject("a stopped exchange requires notes saying why", "outcome_notes_required")
    if session.outcome is ExchangeOutcome.COMPLETED and session.units_used < 1:
        reject("a completed exchange used at least one donor unit", "units_used_required")
    return validation.cleaned_record(
        session, session_id=validation.require_identifier,
        plan_id=validation.require_identifier, patient_ref=validation.require_identifier,
        machine_id=validation.require_identifier, recorded_by=validation.require_text)


@dataclass(frozen=True)
class SessionAssessment(Reasoned, SessionRef):
    target_met: bool
    hbs_met: bool | None
    haematocrit_met: bool | None


def _haematocrit_band(plan: ExchangePlan,
                      post: Fraction | None) -> tuple[bool | None, str | None]:
    """Whether measured haematocrit landed within the target band."""
    if post is None:
        return None, "post_haematocrit_missing"
    if post > plan.target_haematocrit + HAEMATOCRIT_BAND:
        return False, "post_haematocrit_above_target_band"
    if post < plan.target_haematocrit - HAEMATOCRIT_BAND:
        return False, "post_haematocrit_below_target_band"
    return True, None


def assess_session(plan: ExchangePlan, session: ExchangeSession) -> SessionAssessment:
    """Judge a session on measured results against its plan's targets."""
    if session.plan_id != plan.plan_id:
        reject(f"session {session.session_id} is for plan {session.plan_id}, "
               f"not {plan.plan_id}", "session_plan_mismatch")
    session_reasons: list[str] = []
    if session.outcome is ExchangeOutcome.STOPPED:
        session_reasons.append("session_stopped")
    hbs_met = None if session.post_hbs is None else session.post_hbs <= plan.target_hbs
    if hbs_met is None:
        session_reasons.append("post_hbs_missing")
    elif not hbs_met:
        session_reasons.append("post_hbs_above_target")
    haematocrit_met, band_reason = _haematocrit_band(plan, session.post_haematocrit)
    if band_reason is not None:
        session_reasons.append(band_reason)
    return SessionAssessment(session.session_id, not session_reasons, hbs_met, haematocrit_met,
                             reason_codes=tuple(session_reasons))


def verdict_text(target_met: bool, reason_codes: tuple[str, ...]) -> str:
    """One wording for a target verdict, in audit rows and CLI alike."""
    return "target met" if target_met else "target not met: " + ", ".join(reason_codes)


@dataclass(frozen=True)
class ExchangeSummary(Reasoned, PatientRef):
    """A patient's exchange history: volume, units, iron, attainment."""

    plans: int
    sessions: int
    completed_sessions: int
    stopped_sessions: int
    units_used: int
    donor_rbc_supplied_ml: Fraction
    planned_net_iron_mg: Fraction
    gross_iron_infused_mg: Fraction
    target_met_sessions: int
    latest_post_hbs: Fraction | None
    latest_target_met: bool | None


def summarise(patient_ref: str, plans: tuple[ExchangePlan, ...],
              sessions: tuple[ExchangeSession, ...]) -> ExchangeSummary:
    """Aggregate one patient's plans and sessions, oldest plan first.

    Gross iron infused counts every donor unit actually given;
    planned net iron is the plans' net balance. The gap between
    them is the iron exchange removed, which a top-up programme
    giving the same units would have left in the patient.
    """
    by_plan = {plan.plan_id: plan for plan in plans}
    paired = [(item, assess_session(by_plan[item.plan_id], item)) for item in sessions]
    assessments = [assessment for _item, assessment in paired]
    supplied = sum((item.units_used * by_plan[item.plan_id].unit_rbc_ml
                    for item in sessions), Fraction(0))
    completed = [item for item in sessions if item.outcome is ExchangeOutcome.COMPLETED]
    completed_assessments = [assessment for item, assessment in paired
                             if item.outcome is ExchangeOutcome.COMPLETED]
    latest_assessment = completed_assessments[-1] if completed_assessments else None
    reasons = latest_assessment.reason_codes if latest_assessment else ("no_completed_session",)
    measured = [item.post_hbs for item in sessions if item.post_hbs is not None]
    return ExchangeSummary(
        patient_ref, len(plans), len(sessions), len(completed),
        len(sessions) - len(completed), sum(item.units_used for item in sessions),
        supplied, sum((plan.net_iron_mg for plan in plans), Fraction(0)),
        supplied * IRON_MG_PER_ML_RBC,
        sum(1 for item in assessments if item.target_met),
        measured[-1] if measured else None,
        latest_assessment.target_met if latest_assessment else None,
        reason_codes=reasons)
