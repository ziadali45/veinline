"""Audit topic/cycle/case domain rules."""

from __future__ import annotations

from datetime import date

import pytest

from conftest import NOW, refused
from veinline.audit_cycles import (
    AuditActionPlan,
    AuditCase,
    AuditCycle,
    AuditFinding,
    AuditTopic,
    AuditTopicKind,
    CriterionOutcome,
    CycleStatus,
    SampleSource,
    compare_cycles,
    compliance,
    validate_action_plan,
    validate_case,
    validate_cycle,
    validate_topic,
)
from veinline.errors import VeinlineError


def make_topic(**overrides: object) -> AuditTopic:
    values: dict[str, object] = {
        "topic_id": "TOP-1", "kind": AuditTopicKind.CONSENT, "title": "Consent recorded",
        "standard": "Written consent before transfusion", "target_percent": 90,
        "criteria": ("consent_form", "indication_documented")}
    values.update(overrides)
    return AuditTopic(**values)  # type: ignore[arg-type]


def make_cycle(**overrides: object) -> AuditCycle:
    values: dict[str, object] = {
        "cycle_id": "CYC-1", "topic_id": "TOP-1", "period_start": date(2026, 11, 1),
        "period_end": date(2026, 11, 30), "sample_criteria": "all red-cell transfusions",
        "sample_source": SampleSource.TRANSFUSION_RECORDS, "target_sample_size": 20,
        "lead_auditor": "auditor-1"}
    values.update(overrides)
    return AuditCycle(**values)  # type: ignore[arg-type]


def test_topic_target_is_exact_fraction() -> None:
    topic = validate_topic(make_topic(target_percent=95))
    assert str(topic.target) == "19/20"


@pytest.mark.parametrize(("overrides", "code"), [
    ({"criteria": ()}, "audit_criteria_required"),
    ({"criteria": ("consent_form", "consent_form")}, "duplicate_criterion"),
    ({"criteria": tuple(f"criterion_{index}" for index in range(21))}, "too_many_criteria"),
    ({"target_percent": 0}, "target_percent_out_of_range"),
    ({"target_percent": 101}, "target_percent_out_of_range"),
])
def test_topic_refusals(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_topic(make_topic(**overrides)))


def test_cycle_lifecycle_is_guarded() -> None:
    cycle = validate_cycle(make_cycle())
    collecting = cycle.transition_to(CycleStatus.COLLECTING)
    analysing = collecting.transition_to(CycleStatus.ANALYSING)
    assert analysing.transition_to(CycleStatus.ACTION).transition_to(
        CycleStatus.CLOSED).is_closed
    refused("invalid_audit_cycle_transition",
            lambda: cycle.transition_to(CycleStatus.CLOSED))
    refused("invalid_audit_cycle_transition",
            lambda: collecting.transition_to(CycleStatus.CLOSED))


@pytest.mark.parametrize(("overrides", "code"), [
    ({"period_end": date(2026, 10, 31)}, "audit_period_inverted"),
    ({"previous_cycle_id": "CYC-1"}, "audit_cycle_self_predecessor"),
    ({"status": CycleStatus.CLOSED}, "closed_at_required"),
    ({"status": CycleStatus.CLOSED, "closed_at": NOW, "conclusion": "  "},
     "conclusion_required"),
    ({"closed_at": NOW}, "closed_at_on_open_cycle"),
])
def test_cycle_refusals(overrides: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_cycle(make_cycle(**overrides)))


def test_case_must_judge_every_criterion_once() -> None:
    topic = validate_topic(make_topic())
    case = AuditCase("CASE-1", "CYC-1", "PAT-REF-1", "auditor-1", NOW,
                     source_record_id="TX-1")
    findings = (AuditFinding("CASE-1", "consent_form", CriterionOutcome.MET),
                AuditFinding("CASE-1", "indication_documented", CriterionOutcome.NOT_MET))
    checked, judged = validate_case(case, findings, topic)
    assert checked.case_ref == "PAT-REF-1" and len(judged) == 2
    refused("audit_findings_incomplete", lambda: validate_case(case, findings[:1], topic))
    with pytest.raises(VeinlineError) as caught:
        CriterionOutcome.parse("partially")
    assert caught.value.code == "unknown_criterion_outcome"
    assert CriterionOutcome.parse("not-applicable") is CriterionOutcome.NOT_APPLICABLE


def _findings(*rows: tuple[str, CriterionOutcome]) -> tuple[AuditFinding, ...]:
    return tuple(AuditFinding(f"CASE-{index}", criterion, outcome)
                 for index, (criterion, outcome) in enumerate(rows, 1))


def test_compliance_excludes_not_applicable_exactly() -> None:
    topic, cycle = validate_topic(make_topic()), validate_cycle(make_cycle())
    met, not_met, na = (CriterionOutcome.MET, CriterionOutcome.NOT_MET,
                        CriterionOutcome.NOT_APPLICABLE)
    result = compliance(topic, cycle, _findings(
        ("consent_form", met), ("consent_form", met), ("consent_form", not_met),
        ("consent_form", na), ("indication_documented", met),
        ("indication_documented", na), ("indication_documented", na)), cases=4)
    by_name = {item.criterion: item for item in result.criteria}
    assert str(by_name["consent_form"].fraction) == "2/3"
    assert str(by_name["indication_documented"].fraction) == "1"
    assert str(result.overall) == "3/4"  # pooled, not the mean of 2/3 and 1
    assert result.below_target and result.weak_criteria == ("consent_form",)
    empty = compliance(topic, cycle, (), cases=0)
    assert empty.overall is None and not empty.below_target


def test_reaudit_comparison_deltas_are_exact() -> None:
    topic, cycle = validate_topic(make_topic()), validate_cycle(make_cycle())
    met, not_met = CriterionOutcome.MET, CriterionOutcome.NOT_MET
    before = compliance(topic, cycle, _findings(
        ("consent_form", met), ("consent_form", not_met), ("consent_form", not_met),
        ("consent_form", not_met), ("indication_documented", met),
        ("indication_documented", met)), cases=4)
    after = compliance(topic, make_cycle(cycle_id="CYC-2"), _findings(
        ("consent_form", met), ("consent_form", met), ("consent_form", met),
        ("consent_form", not_met), ("indication_documented", met),
        ("indication_documented", not_met)), cases=4)
    compared = compare_cycles(after, before)
    assert str(compared.overall_delta) == "1/6"
    assert compared.improved == ("consent_form",)
    assert compared.regressed == ("indication_documented",)
    other = compliance(make_topic(topic_id="TOP-2"), cycle, (), cases=0)
    refused("audit_topics_differ", lambda: compare_cycles(after, other))


def test_action_plan_criterion_must_belong_to_topic() -> None:
    topic = validate_topic(make_topic())
    plan = AuditActionPlan("ACT-1", "CYC-1", "consent prompt in order set",
                           "quality-1", date(2027, 1, 31), criterion="consent_form",
                           capa_id="CAPA-1", nonconformance_id="NC-1")
    assert validate_action_plan(plan, topic).capa_id == "CAPA-1"
    refused("unknown_audit_criterion", lambda: validate_action_plan(
        AuditActionPlan("ACT-2", "CYC-1", "x", "quality-1", date(2027, 1, 31),
                        criterion="wastage"), topic))


def test_comparison_against_an_empty_cycle_has_no_delta() -> None:
    judged_topic = validate_topic(make_topic())
    judged = compliance(judged_topic, validate_cycle(make_cycle()), _findings(
        ("consent_form", CriterionOutcome.MET),
        ("indication_documented", CriterionOutcome.NOT_MET)), cases=1)
    empty = compliance(judged_topic, make_cycle(cycle_id="CYC-EMPTY"), (), cases=0)
    for compared in (compare_cycles(empty, judged), compare_cycles(judged, empty)):
        assert compared.overall_delta is None
        assert [row.delta for row in compared.criteria] == [None, None]
        assert compared.improved == () and compared.regressed == ()
    # Exactly twenty criteria is the accepted boundary, twenty-one refused above.
    twenty = tuple(f"boundary_criterion_{index}" for index in range(20))
    assert validate_topic(make_topic(criteria=twenty)).criteria == twenty
