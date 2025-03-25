"""Audit cycle persistence: topics, cycles, sampled cases."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

from conftest import ACTOR, NOW, refused, seed_unit
from test_audit_cycle_domain import make_cycle, make_topic
from veinline.audit_cycle_store import AuditCycleStore
from veinline.audit_cycles import (
    AuditActionPlan,
    AuditCase,
    AuditFinding,
    CriterionOutcome,
    CycleStatus,
)
from veinline.quality import (
    CapaAction,
    CapaKind,
    Nonconformance,
    NonconformanceSeverity,
    QualityArea,
)
from veinline.quality_store import QualityStore
from veinline.store import Store
from veinline.timeutil import format_datetime


def seeded(store: Store) -> AuditCycleStore:
    audits = AuditCycleStore(store)
    audits.add_topic(make_topic(), actor=ACTOR)
    audits.add_cycle(make_cycle(), actor=ACTOR)
    return audits


def add_case(audits: AuditCycleStore, case_id: str, ref: str,
             consent: CriterionOutcome, indication: CriterionOutcome) -> None:
    audits.add_case(AuditCase(case_id, "CYC-1", ref, ACTOR, NOW), (
        AuditFinding(case_id, "consent_form", consent),
        AuditFinding(case_id, "indication_documented", indication)), actor=ACTOR)


def test_case_moves_cycle_to_collecting_and_counts_exactly(store: Store) -> None:
    audits = seeded(store)
    met, not_met, na = (CriterionOutcome.MET, CriterionOutcome.NOT_MET,
                        CriterionOutcome.NOT_APPLICABLE)
    add_case(audits, "CASE-1", "REF-1", met, met)
    assert audits.get_cycle("CYC-1").status is CycleStatus.COLLECTING
    add_case(audits, "CASE-2", "REF-2", not_met, na)
    add_case(audits, "CASE-3", "REF-3", met, na)
    result = audits.compliance_for("CYC-1")
    assert result.cases == 3 and result.overall == Fraction(3, 4)
    assert result.below_target  # target 90%
    rows = store.query("SELECT action FROM audit_log WHERE entity_id = 'CASE-1'")
    assert [row[0] for row in rows] == ["audit_case.add"]


def test_duplicate_topic_cycle_and_case_ref_refused(store: Store) -> None:
    audits = seeded(store)
    refused("duplicate_audit_topic", lambda: audits.add_topic(make_topic(), actor=ACTOR))
    refused("duplicate_audit_cycle", lambda: audits.add_cycle(make_cycle(), actor=ACTOR))
    add_case(audits, "CASE-1", "REF-1", CriterionOutcome.MET, CriterionOutcome.MET)
    refused("duplicate_case_ref", lambda: add_case(
        audits, "CASE-2", "REF-1", CriterionOutcome.MET, CriterionOutcome.MET))
    refused("audit_topic_not_found", lambda: audits.get_topic("TOP-404"))
    refused("blank_actor", lambda: audits.add_topic(make_topic(topic_id="TOP-2"), actor=" "))


def test_cycle_references_are_checked(store: Store) -> None:
    audits = seeded(store)
    refused("hospital_not_found", lambda: audits.add_cycle(
        make_cycle(cycle_id="CYC-2", hospital_id="HOSP-404"), actor=ACTOR))
    refused("reaudit_period_overlaps", lambda: audits.add_cycle(
        make_cycle(cycle_id="CYC-2", previous_cycle_id="CYC-1"), actor=ACTOR))
    reaudit = audits.add_cycle(make_cycle(
        cycle_id="CYC-2", previous_cycle_id="CYC-1",
        period_start=date(2026, 12, 1), period_end=date(2026, 12, 31)), actor=ACTOR)
    assert reaudit.previous_cycle_id == "CYC-1"
    assert [cycle.cycle_id for cycle in audits.list_cycles(topic_id="TOP-1")] == [
        "CYC-1", "CYC-2"]


def test_below_target_close_needs_action_plan_linked_to_capa(store: Store) -> None:
    audits = seeded(store)
    add_case(audits, "CASE-1", "REF-1", CriterionOutcome.NOT_MET, CriterionOutcome.MET)
    result = audits.analyse_cycle("CYC-1", actor=ACTOR, at=NOW)
    assert result.overall == Fraction(1, 2) and result.below_target
    refused("audit_cycle_not_collecting", lambda: add_case(
        audits, "CASE-2", "REF-2", CriterionOutcome.MET, CriterionOutcome.MET))
    refused("audit_action_plan_required", lambda: audits.close_cycle(
        "CYC-1", actor=ACTOR, at=NOW, conclusion="consent gaps"))
    quality = QualityStore(store)
    quality.raise_nonconformance(Nonconformance(
        "NC-1", QualityArea.CLINICAL, NonconformanceSeverity.MAJOR, "consent gaps",
        NOW, ACTOR, root_cause="no prompt in order set"), actor=ACTOR)
    quality.add_capa_action(CapaAction(
        "CAPA-1", "NC-1", CapaKind.CORRECTIVE, "add consent prompt", "quality-1",
        date(2027, 1, 31)), actor=ACTOR)
    plan = audits.add_action_plan(AuditActionPlan(
        "ACT-1", "CYC-1", "consent prompt in order set", "quality-1", date(2027, 1, 31),
        criterion="consent_form", capa_id="CAPA-1"), actor=ACTOR)
    assert plan.nonconformance_id == "NC-1"  # derived from the CAPA link
    assert audits.get_cycle("CYC-1").status is CycleStatus.ACTION
    closed = audits.close_cycle("CYC-1", actor=ACTOR, at=NOW, conclusion="action planned")
    assert closed.is_closed and closed.conclusion == "action planned"


def test_reaudit_compare_and_sample_candidates(store: Store) -> None:

    audits = seeded(store)
    add_case(audits, "CASE-1", "REF-1", CriterionOutcome.NOT_MET, CriterionOutcome.MET)
    audits.analyse_cycle("CYC-1", actor=ACTOR, at=NOW)
    audits.add_cycle(make_cycle(cycle_id="CYC-2", previous_cycle_id="CYC-1",
                                period_start=date(2026, 12, 1),
                                period_end=date(2026, 12, 31)), actor=ACTOR)
    audits.add_case(AuditCase("CASE-2", "CYC-2", "REF-2", ACTOR, NOW), (
        AuditFinding("CASE-2", "consent_form", CriterionOutcome.MET),
        AuditFinding("CASE-2", "indication_documented", CriterionOutcome.MET)), actor=ACTOR)
    compared = audits.compare("CYC-2")
    assert compared.overall_delta == Fraction(1, 2)
    assert compared.improved == ("consent_form",)
    refused("audit_no_previous_cycle", lambda: audits.compare("CYC-1"))
    # One transfusion in the December period is the next sample.
    seed_unit(store, "U-1", None)
    stamp = format_datetime(NOW)
    for sql in [
            "INSERT INTO hospitals (hospital_id, name) VALUES ('H-1', 'General')",
            "INSERT INTO recipients (recipient_ref, blood_group, registered_at, registered_by)"
            f" VALUES ('REF-9', 'O-', '{stamp}', 'n-1')",
            "INSERT INTO hospital_orders (order_id, hospital_id, urgency, placed_at,"
            f" required_by, placed_by) VALUES ('ORD-1', 'H-1', 'urgent', '{stamp}',"
            f" '{stamp}', 'n-1')",
            "INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
            f" patient_ref, quantity, required_by) VALUES ('L-1', 'ORD-1', 'red_cells',"
            f" 'O-', 'REF-9', 1, '{stamp}')",
            "INSERT INTO allocations (allocation_id, line_id, order_id, unit_id, exact_group,"
            f" allocated_at, reservation_expires_at, allocated_by) VALUES ('AL-1', 'L-1',"
            f" 'ORD-1', 'U-1', 1, '{stamp}', '{stamp}', 'n-1')",
            "INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
            f" VALUES ('ISS-1', 'ORD-1', 'H-1', '{stamp}', 'n-1')",
            "INSERT INTO transfusions (transfusion_id, unit_id, recipient_ref, hospital_id,"
            " order_id, issue_id, allocation_id, transfused_at, outcome, volume_ml,"
            f" recorded_by) VALUES ('TX-1', 'U-1', 'REF-9', 'H-1', 'ORD-1', 'ISS-1',"
            f" 'AL-1', '{stamp}', 'completed', 280, 'n-1')"]:
        store.execute(sql)
    candidates = audits.sample_candidates("CYC-2")
    assert [(item.source_record_id, item.case_ref) for item in candidates] == [
        ("TX-1", "REF-9")]
