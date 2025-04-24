"""Audit cycle persistence: topics, cycles, sampled cases."""

from __future__ import annotations

from datetime import date
from fractions import Fraction

from conftest import ACTOR, NOW, refused, seed_unit
from haemovigilance_helpers import seed_issue
from order_helpers import issued_order
from test_audit_cycle_domain import make_cycle, make_topic
from veinline.audit_cycle_store import AuditCycleStore
from veinline.audit_cycles import (
    AuditActionPlan,
    AuditCase,
    AuditFinding,
    CriterionOutcome,
    CycleStatus,
    SampleSource,
)
from veinline.blood import BloodGroup
from veinline.quality import (
    CapaAction,
    CapaKind,
    Nonconformance,
    NonconformanceSeverity,
    QualityArea,
)
from veinline.quality_store import QualityStore
from veinline.recipient_store import RecipientStore
from veinline.recipients import Recipient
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
    quality_records = QualityStore(store)
    quality_records.raise_nonconformance(Nonconformance(
        "NC-1", QualityArea.CLINICAL, NonconformanceSeverity.MAJOR, "consent gaps",
        NOW, ACTOR, root_cause="no prompt in order set"), actor=ACTOR)
    quality_records.add_capa_action(CapaAction(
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


def test_new_cycle_must_start_planned_and_reaudit_same_topic(store: Store) -> None:
    topic_guard_store = seeded(store)
    refused("audit_cycle_must_start_planned", lambda: topic_guard_store.add_cycle(
        make_cycle(cycle_id="CYC-EARLY", status=CycleStatus.COLLECTING), actor=ACTOR))
    topic_guard_store.add_topic(
        make_topic(topic_id="TOP-WASTAGE", title="Wastage reviewed"), actor=ACTOR)
    refused("audit_topics_differ", lambda: topic_guard_store.add_cycle(make_cycle(
        cycle_id="CYC-WRONG-TOPIC", topic_id="TOP-WASTAGE", previous_cycle_id="CYC-1",
        period_start=date(2026, 12, 1), period_end=date(2026, 12, 31)), actor=ACTOR))
    refused("audit_cycle_not_found", lambda: topic_guard_store.get_cycle("CYC-WRONG-TOPIC"))
    assert [cycle.cycle_id for cycle in topic_guard_store.list_cycles()] == ["CYC-1"]


def test_analyse_without_sampled_cases_refused(store: Store) -> None:
    empty_cycle_store = seeded(store)
    refused("audit_cycle_no_cases",
            lambda: empty_cycle_store.analyse_cycle("CYC-1", actor=ACTOR, at=NOW))
    # A collecting cycle with no cases is unreachable through add_case
    # (the first case is what moves it there); the guard still holds
    # if stored state ever says otherwise.
    store.execute("UPDATE audit_cycles SET status = 'collecting' WHERE cycle_id = 'CYC-1'")
    refused("audit_cycle_no_cases",
            lambda: empty_cycle_store.analyse_cycle("CYC-1", actor=ACTOR, at=NOW))
    assert empty_cycle_store.get_cycle("CYC-1").status is CycleStatus.COLLECTING
    assert empty_cycle_store.cases_for("CYC-1") == ()


def test_action_plan_guards_and_nonconformance_only_link(store: Store) -> None:
    action_guard_store = seeded(store)
    add_case(action_guard_store, "CASE-GUARD", "REF-GUARD",
             CriterionOutcome.NOT_MET, CriterionOutcome.MET)
    early = AuditActionPlan("ACT-EARLY", "CYC-1", "prompt before analysis",
                            "quality-2", date(2026, 12, 15))
    refused("audit_cycle_not_analysed",
            lambda: action_guard_store.add_action_plan(early, actor=ACTOR))
    action_guard_store.analyse_cycle("CYC-1", actor=ACTOR, at=NOW)
    refused("audit_action_due_before_period", lambda: action_guard_store.add_action_plan(
        AuditActionPlan("ACT-LATE-DUE", "CYC-1", "due inside audited period",
                        "quality-2", date(2026, 11, 29)), actor=ACTOR))
    quality_records = QualityStore(store)
    for nc_id, summary in (("NC-CONSENT", "consent form missing"),
                           ("NC-LABELLING", "sample label illegible")):
        quality_records.raise_nonconformance(Nonconformance(
            nc_id, QualityArea.CLINICAL, NonconformanceSeverity.MINOR, summary,
            NOW, ACTOR, root_cause=f"cause behind {summary}"), actor=ACTOR)
    quality_records.add_capa_action(CapaAction(
        "CAPA-CONSENT", "NC-CONSENT", CapaKind.CORRECTIVE, "order-set prompt",
        "quality-2", date(2027, 2, 28)), actor=ACTOR)
    refused("audit_capa_mismatch", lambda: action_guard_store.add_action_plan(AuditActionPlan(
        "ACT-MISMATCH", "CYC-1", "prompt claimed against labelling",
        "quality-2", date(2027, 2, 28), capa_id="CAPA-CONSENT",
        nonconformance_id="NC-LABELLING"), actor=ACTOR))
    refused("nonconformance_not_found", lambda: action_guard_store.add_action_plan(AuditActionPlan(
        "ACT-ORPHAN", "CYC-1", "answers a missing record", "quality-2",
        date(2027, 2, 28), nonconformance_id="NC-404"), actor=ACTOR))
    # Due exactly on the period end is allowed; an NC-only link is kept as named.
    plan = action_guard_store.add_action_plan(AuditActionPlan(
        "ACT-NC-ONLY", "CYC-1", "consent prompt without CAPA", "quality-2",
        date(2026, 11, 30), nonconformance_id="NC-CONSENT"), actor=ACTOR)
    assert (plan.capa_id, plan.nonconformance_id) == (None, "NC-CONSENT")
    stored_actions = action_guard_store.actions_for("CYC-1")
    assert [action.action_id for action in stored_actions] == ["ACT-NC-ONLY"]


def test_sample_candidates_from_crossmatch_records(store: Store) -> None:
    crossmatch_sampler = seeded(store)
    issued_order(store, quantity=1)
    crossmatch_sampler.add_cycle(make_cycle(
        cycle_id="CYC-XM", period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
        sample_source=SampleSource.CROSSMATCH_RECORDS,
        sample_criteria="all December crossmatches"), actor=ACTOR)
    candidates = crossmatch_sampler.sample_candidates("CYC-XM")
    stored_id = store.scalar("SELECT crossmatch_id FROM crossmatches")
    assert [(item.source_record_id, item.case_ref, item.occurred_on)
            for item in candidates] == [(stored_id, "PAT-77", date(2026, 12, 24))]


def test_sample_candidates_scoped_to_cycle_hospital(store: Store) -> None:
    hospital_sampler = seeded(store)
    seed_issue(store, "U-HOME")
    seed_issue(store, "U-AWAY", hospital_id="H-2", order_id="ORD-AWAY")
    recipient_records = RecipientStore(store)
    recipient_records.register_recipient(
        Recipient("PAT-77", BloodGroup.A_POS, NOW, ACTOR), actor=ACTOR)
    for unit_id, tx_id in (("U-HOME", "TX-HOME"), ("U-AWAY", "TX-AWAY")):
        recipient_records.record_transfusion(unit_id, "PAT-77", actor=ACTOR, transfused_at=NOW,
                                      volume_ml=250, transfusion_id=tx_id)
    hospital_sampler.add_cycle(make_cycle(
        cycle_id="CYC-HOME", hospital_id="H-1", period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31)), actor=ACTOR)
    scoped = hospital_sampler.sample_candidates("CYC-HOME")
    assert [(item.source_record_id, item.case_ref) for item in scoped] == [
        ("TX-HOME", "PAT-77")]
    assert scoped[0].occurred_on == date(2026, 12, 24)
