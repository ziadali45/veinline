"""Donor-safety domain: taxonomy, exact grading, rates, trend."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import refused
from veinline import donor_safety as ds
from veinline.reactions import AlternativeCause, ImputabilityLevel

NOW = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)


def make_event(event_id: str = "EV-1", *, event_type: ds.DonorEventType =
               ds.DonorEventType.VASOVAGAL, evidence: tuple[str, ...] =
               ("observed_on_site",), onset_minutes: int = 5,
               occurred_at: datetime = NOW, site_name: str = "Cairo centre",
               experience: ds.DonorExperience = ds.DonorExperience.FIRST_TIME,
               risk_factors: tuple[str, ...] = (),
               alternative: AlternativeCause = AlternativeCause.NONE,
               ) -> ds.DonorSafetyEvent:
    assessed = ds.assess_event(event_type, onset_minutes=onset_minutes,
                               evidence=evidence, alternative=alternative)
    return ds.DonorSafetyEvent(
        event_id=event_id, donor_id="D-1", donation_id="DON-1",
        event_type=event_type, severity=assessed.severity,
        imputability=assessed.imputability, alternative_cause=alternative,
        site_name=site_name, experience=experience, occurred_at=occurred_at,
        reported_at=occurred_at + timedelta(hours=1),
        onset_minutes=onset_minutes, symptoms="felt faint", treatment="rest",
        evidence=evidence, risk_factors=risk_factors,
        follow_up_due_at=ds.follow_up_due_at(event_type, assessed.severity,
                                             occurred_at),
        actor="nurse-1")


def test_taxonomy_covers_required_types_with_policy() -> None:
    required = {"vasovagal", "haematoma", "nerve_injury", "arterial_puncture",
                "citrate_toxicity"}
    assert required <= {t.value for t in ds.DonorEventType}
    nerve = ds.definition_for(ds.DonorEventType.NERVE_INJURY)
    assert (nerve.category, nerve.onset_window_minutes) == ("local", 43200)
    assert nerve.alert_per_10000 == Fraction(1)
    arterial = ds.definition_for(ds.DonorEventType.ARTERIAL_PUNCTURE)
    assert arterial.alert_per_10000 == Fraction(1, 2)
    assert ds.definition_for(ds.DonorEventType.CITRATE_TOXICITY).category == "systemic"


@pytest.mark.parametrize(("evidence", "grade"), [
    ((), ds.DonorSeverityGrade.GRADE_1),
    (("symptoms_resolved_on_site",), ds.DonorSeverityGrade.GRADE_1),
    (("loss_of_consciousness",), ds.DonorSeverityGrade.GRADE_2),
    (("medical_treatment", "prolonged_recovery"), ds.DonorSeverityGrade.GRADE_2),
    (("hospitalisation",), ds.DonorSeverityGrade.GRADE_3),
    (("persistent_deficit", "medical_treatment"), ds.DonorSeverityGrade.GRADE_3),
    (("life_threatening_intervention", "hospitalisation"),
     ds.DonorSeverityGrade.GRADE_4),
    (("death", "life_threatening_intervention"), ds.DonorSeverityGrade.GRADE_5),
])
def test_severity_is_worst_cited_outcome(evidence: tuple[str, ...],
                                         grade: ds.DonorSeverityGrade) -> None:
    assessed = ds.assess_event(ds.DonorEventType.VASOVAGAL, onset_minutes=5,
                               evidence=evidence,
                               alternative=AlternativeCause.NONE)
    assert assessed.severity is grade
    assert assessed.severity.is_severe is (grade.number >= 3)


@pytest.mark.parametrize(("kind", "onset", "evidence", "alternative", "level"), [
    (ds.DonorEventType.NERVE_INJURY, 60, ("nerve_conduction_abnormal",),
     AlternativeCause.NONE, ImputabilityLevel.DEFINITE),
    (ds.DonorEventType.NERVE_INJURY, 60, ("nerve_conduction_abnormal",),
     AlternativeCause.POSSIBLE, ImputabilityLevel.PROBABLE),
    (ds.DonorEventType.ARTERIAL_PUNCTURE, 2, ("pulsatile_flow_observed",),
     AlternativeCause.NONE, ImputabilityLevel.DEFINITE),
    (ds.DonorEventType.CITRATE_TOXICITY, 30, ("calcium_response",),
     AlternativeCause.NONE, ImputabilityLevel.PROBABLE),
    (ds.DonorEventType.CITRATE_TOXICITY, 30, ("calcium_response",),
     AlternativeCause.POSSIBLE, ImputabilityLevel.POSSIBLE),
    (ds.DonorEventType.VASOVAGAL, 5, (), AlternativeCause.NONE,
     ImputabilityLevel.POSSIBLE),
    (ds.DonorEventType.VASOVAGAL, 5000, ("observed_on_site",),
     AlternativeCause.NONE, ImputabilityLevel.UNLIKELY),
    (ds.DonorEventType.VASOVAGAL, 5000, ("alternative_diagnosis_confirmed",),
     AlternativeCause.NONE, ImputabilityLevel.EXCLUDED),
    (ds.DonorEventType.HAEMATOMA, 60, ("imaging_confirmed",),
     AlternativeCause.DEFINITE, ImputabilityLevel.UNLIKELY),
    (ds.DonorEventType.HAEMATOMA, 60, ("alternative_diagnosis_confirmed",),
     AlternativeCause.NONE, ImputabilityLevel.EXCLUDED),
])
def test_imputability_rules(kind: ds.DonorEventType, onset: int,
                            evidence: tuple[str, ...],
                            alternative: AlternativeCause,
                            level: ImputabilityLevel) -> None:
    assessed = ds.assess_event(kind, onset_minutes=onset, evidence=evidence,
                               alternative=alternative)
    assert assessed.imputability is level
    window = ds.definition_for(kind).onset_window_minutes
    assert assessed.timing_compatible is (onset <= window)


def test_unknown_and_inapplicable_codes_refused() -> None:
    refused("unknown_evidence", lambda: ds.normalise_evidence(("telepathy",)))
    refused("unknown_risk_factor",
            lambda: ds.normalise_risk_factors(("bad_luck",),
                                              ds.DonorEventType.VASOVAGAL))
    refused("risk_factor_not_applicable",
            lambda: ds.normalise_risk_factors(("high_citrate_rate",),
                                              ds.DonorEventType.HAEMATOMA))
    factors = ds.normalise_risk_factors(("young-donor", "young_donor", "fasting"),
                                        ds.DonorEventType.VASOVAGAL)
    assert factors == ("young_donor", "fasting")


def test_validate_event_exactness() -> None:
    event = make_event(risk_factors=("first_time_donation", "young_donor"))
    checked = ds.validate_event(event, now=NOW + timedelta(days=1))
    assert checked.follow_up_due_at == NOW + timedelta(days=2)
    refused("severity_evidence_mismatch", lambda: ds.validate_event(
        replace(event, severity=ds.DonorSeverityGrade.GRADE_3),
        now=NOW + timedelta(days=1)))
    refused("imputability_evidence_mismatch", lambda: ds.validate_event(
        replace(event, imputability=ImputabilityLevel.DEFINITE),
        now=NOW + timedelta(days=1)))
    refused("follow_up_due_mismatch", lambda: ds.validate_event(
        replace(event, follow_up_due_at=NOW + timedelta(days=9)),
        now=NOW + timedelta(days=1)))
    refused("first_time_factor_on_repeat", lambda: ds.validate_event(
        replace(event, experience=ds.DonorExperience.REPEAT),
        now=NOW + timedelta(days=1)))
    refused("negative_onset_minutes", lambda: ds.validate_event(
        replace(event, onset_minutes=-1), now=NOW + timedelta(days=1)))
    refused("future_reported_at", lambda: ds.validate_event(event, now=NOW))


def test_severe_event_chased_next_day() -> None:
    severe = make_event(event_type=ds.DonorEventType.NERVE_INJURY,
                        evidence=("persistent_deficit",), onset_minutes=1440)
    assert severe.severity is ds.DonorSeverityGrade.GRADE_3
    assert severe.follow_up_due_at == NOW + timedelta(days=1)
    mild_nerve = make_event(event_type=ds.DonorEventType.NERVE_INJURY,
                            evidence=(), onset_minutes=1440)
    assert mild_nerve.follow_up_due_at == NOW + timedelta(days=14)


def make_follow_up(outcome: ds.FollowUpOutcome, *, days: int = 2,
                   next_due_days: int | None = None) -> ds.DonorSafetyFollowUp:
    attempted = NOW + timedelta(days=days)
    return ds.DonorSafetyFollowUp(
        followup_id="FU-1", event_id="EV-1", attempted_at=attempted,
        method=ds.FollowUpMethod.PHONE, outcome=outcome,
        symptoms_resolved=outcome is ds.FollowUpOutcome.RESOLVED,
        next_due_at=attempted + timedelta(days=next_due_days)
        if next_due_days else None,
        actor="nurse-1")


def test_follow_up_validation_and_state() -> None:
    event = make_event()
    resolved = make_follow_up(ds.FollowUpOutcome.RESOLVED)
    checked = ds.validate_follow_up(resolved, event=event, now=NOW + timedelta(days=3))
    state = ds.follow_up_state(event, (checked,), now=NOW + timedelta(days=30))
    assert state.completed and not state.overdue and state.attempts == 1
    refused("next_due_on_completed", lambda: ds.validate_follow_up(
        make_follow_up(ds.FollowUpOutcome.RESOLVED, next_due_days=7),
        event=event, now=NOW + timedelta(days=3)))
    refused("next_due_required", lambda: ds.validate_follow_up(
        make_follow_up(ds.FollowUpOutcome.UNREACHABLE),
        event=event, now=NOW + timedelta(days=3)))
    refused("symptoms_resolved_mismatch", lambda: ds.validate_follow_up(
        replace(resolved, symptoms_resolved=False),
        event=event, now=NOW + timedelta(days=3)))
    open_state = ds.follow_up_state(event, (), now=NOW + timedelta(days=3))
    assert open_state.overdue and open_state.due_at == NOW + timedelta(days=2)
    retry = make_follow_up(ds.FollowUpOutcome.UNREACHABLE, next_due_days=7)
    retry_state = ds.follow_up_state(event, (retry,), now=NOW + timedelta(days=3))
    assert not retry_state.overdue
    assert retry_state.due_at == NOW + timedelta(days=9)


