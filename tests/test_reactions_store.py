"""Reaction workup store: derived verdicts, linkage, audit, listing."""

from datetime import datetime, timedelta, timezone

from conftest import ACTOR, refused, seed_unit
from veinline.reactions import (
    AlternativeCause,
    ImputabilityLevel,
    SeverityGrade,
    TransfusionReactionType,
    VitalSigns,
)
from veinline.reactions_store import ReactionReport, ReactionsStore
from veinline.store import Store

ONSET = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
PRE = VitalSigns(370, 120, 80, 72, 16, 98)
POST = VitalSigns(390, 85, 60, 110, 28, 88)


def make_report(**overrides: object) -> ReactionReport:
    fields: dict[str, object] = {
        "reaction_id": "RX-1", "patient_ref": "PAT-1", "unit_id": "U-1",
        "reaction_type": TransfusionReactionType.HAEMOLYTIC_ACUTE,
        "onset_at": ONSET, "reported_at": ONSET + timedelta(hours=1),
        "onset_minutes": 45, "symptoms": "rigors and dark urine",
        "pre_vitals": PRE, "post_vitals": POST,
        "evidence": ("repeat_group_mismatch", "transfusion_stopped",
                     "treatment_given", "icu_admission"),
        "completed_tests": ("clerical_check", "repeat_group", "dat")}
    fields.update(overrides)
    return ReactionReport(**fields)  # type: ignore[arg-type]


def seeded(store: Store) -> ReactionsStore:
    seed_unit(store, "U-1", None)
    seed_unit(store, "U-2", None)
    return ReactionsStore(store)


def test_report_derives_grade_and_imputability_and_audits(store: Store) -> None:
    reactions = seeded(store)
    reaction = reactions.report(make_report(), actor=ACTOR)
    assert reaction.grade is SeverityGrade.GRADE_3  # icu_admission
    assert reaction.imputability is ImputabilityLevel.DEFINITE
    assert reaction.recorded_by == ACTOR
    assert reactions.get_reaction("RX-1") == reaction
    assert reactions.vitals("RX-1") == (PRE, POST)
    assert [item.test_code for item in reactions.workup_items("RX-1")] == [
        "clerical_check", "dat", "repeat_group"]
    audits = store.query(
        "SELECT action, entity_type, entity_id FROM audit_log ORDER BY audit_id")
    assert [(row["action"], row["entity_type"]) for row in audits] == [
        ("reaction_workup.report", "reaction_workup"),
        ("reaction_workup.reported", "component_unit")]


def test_report_refusals(store: Store) -> None:
    reactions = seeded(store)
    refused("unit_not_found", lambda: reactions.report(
        make_report(unit_id="U-404"), actor=ACTOR))
    refused("transfusion_not_found", lambda: reactions.report(
        make_report(transfusion_id="TF-404"), actor=ACTOR))
    reactions.report(make_report(), actor=ACTOR)
    refused("duplicate_reaction", lambda: reactions.report(make_report(), actor=ACTOR))
    refused("blank_actor", lambda: reactions.report(
        make_report(reaction_id="RX-2"), actor=" "))
    refused("reaction_not_found", lambda: reactions.get_reaction("RX-404"))


def test_transfusion_linkage_must_match_patient_and_unit(store: Store) -> None:
    reactions = seeded(store)
    store.execute(
        "INSERT INTO recipients (recipient_ref, blood_group, registered_at,"
        " registered_by) VALUES ('PAT-1', 'O-', '2026-12-24T09:00:00+00:00', 'nurse-1')")
    store.execute(
        "INSERT INTO hospitals (hospital_id, name) VALUES ('H-1', 'North')")
    store.execute(
        "INSERT INTO hospital_orders (order_id, hospital_id, urgency, placed_at,"
        " required_by, placed_by) VALUES ('ORD-1', 'H-1', 'urgent',"
        " '2026-12-24T08:00:00+00:00', '2026-12-24T20:00:00+00:00', 'lab')")
    store.execute(
        "INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
        " patient_ref, quantity, required_by) VALUES ('L-1', 'ORD-1', 'red_cells',"
        " 'O-', 'PAT-1', 1, '2026-12-24T20:00:00+00:00')")
    store.execute(
        "INSERT INTO allocations (allocation_id, line_id, order_id, unit_id,"
        " exact_group, allocated_at, reservation_expires_at, allocated_by) VALUES"
        " ('AL-1', 'L-1', 'ORD-1', 'U-1', 1, '2026-12-24T08:30:00+00:00',"
        " '2026-12-25T08:30:00+00:00', 'tech-1')")
    store.execute(
        "INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
        " VALUES ('ISS-1', 'ORD-1', 'H-1', '2026-12-24T09:00:00+00:00', 'tech-1')")
    store.execute(
        "INSERT INTO transfusions (transfusion_id, unit_id, recipient_ref,"
        " hospital_id, order_id, issue_id, allocation_id, transfused_at, outcome,"
        " volume_ml, recorded_by) VALUES ('TF-1', 'U-1', 'PAT-1', 'H-1', 'ORD-1',"
        " 'ISS-1', 'AL-1', '2026-12-24T09:15:00+00:00', 'stopped', 120, 'nurse-1')")
    reaction = reactions.report(make_report(transfusion_id="TF-1"), actor=ACTOR)
    assert reaction.transfusion_id == "TF-1"
    refused("transfusion_link_mismatch", lambda: reactions.report(
        make_report(reaction_id="RX-2", patient_ref="PAT-2",
                    transfusion_id="TF-1"), actor=ACTOR))


def test_list_reactions_filters(store: Store) -> None:
    reactions = seeded(store)
    reactions.report(make_report(), actor=ACTOR)
    reactions.report(make_report(
        reaction_id="RX-2", unit_id="U-2", patient_ref="PAT-2",
        reaction_type=TransfusionReactionType.FEBRILE, evidence=(),
        alternative_cause=AlternativeCause.POSSIBLE, completed_tests=(),
        post_vitals=VitalSigns(385, 120, 80, 90, 16, 98)), actor=ACTOR)
    assert [r.reaction_id for r in reactions.list_reactions()] == ["RX-1", "RX-2"]
    assert [r.reaction_id for r in reactions.list_reactions(patient_ref="PAT-2")] == ["RX-2"]
    febrile = reactions.list_reactions(
        reaction_type=TransfusionReactionType.FEBRILE)
    assert [r.reaction_id for r in febrile] == ["RX-2"]
    assert febrile[0].grade is SeverityGrade.GRADE_1
    assert febrile[0].imputability is ImputabilityLevel.POSSIBLE
