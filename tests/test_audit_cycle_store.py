"""Audit cycle persistence: topics, cycles, sampled cases."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

from conftest import ACTOR, NOW, refused
from test_audit_cycle_domain import make_cycle, make_topic
from veinline.audit_cycle_store import AuditCycleStore
from veinline.audit_cycles import AuditCase, AuditFinding, CriterionOutcome, CycleStatus
from veinline.store import Store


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
