"""Reaction workup store: derived verdicts, linkage, audit, listing."""

from datetime import date, datetime, timedelta, timezone
from fractions import Fraction

import pytest

from conftest import ACTOR, refused, seed_unit
from veinline.reactions import (
    AlternativeCause,
    ImputabilityLevel,
    SeverityGrade,
    TransfusionReaction,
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
    return ReactionReport(**{**fields, **overrides})  # type: ignore[arg-type]


def report_default(reactions: ReactionsStore) -> TransfusionReaction:
    return reactions.report(make_report(), actor=ACTOR)


@pytest.fixture()
def reactions(store: Store) -> ReactionsStore:
    seed_unit(store, "U-1", None)
    seed_unit(store, "U-2", None)
    return ReactionsStore(store)


def test_report_derives_grade_and_imputability_and_audits(store: Store,
        reactions: ReactionsStore) -> None:
    reaction = report_default(reactions)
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


def test_report_refusals(store: Store, reactions: ReactionsStore) -> None:
    refused("unit_not_found", lambda: reactions.report(
        make_report(unit_id="U-404"), actor=ACTOR))
    refused("transfusion_not_found", lambda: reactions.report(
        make_report(transfusion_id="TF-404"), actor=ACTOR))
    report_default(reactions)
    refused("duplicate_reaction", lambda: report_default(reactions))
    refused("blank_actor", lambda: reactions.report(
        make_report(reaction_id="RX-2"), actor=" "))
    refused("reaction_not_found", lambda: reactions.get_reaction("RX-404"))


def seed_transfusion_chain(store: Store) -> None:
    for sql in [
        "INSERT INTO recipients (recipient_ref, blood_group, registered_at,"
        " registered_by) VALUES ('PAT-1', 'O-', '2026-12-24T09:00:00+00:00', 'nurse-1')",
        "INSERT INTO hospitals (hospital_id, name) VALUES ('H-1', 'North')",
        "INSERT INTO hospital_orders (order_id, hospital_id, urgency, placed_at,"
        " required_by, placed_by) VALUES ('ORD-1', 'H-1', 'urgent',"
        " '2026-12-24T08:00:00+00:00', '2026-12-24T20:00:00+00:00', 'lab')",
        "INSERT INTO order_lines (line_id, order_id, component_type, patient_group,"
        " patient_ref, quantity, required_by) VALUES ('L-1', 'ORD-1', 'red_cells',"
        " 'O-', 'PAT-1', 1, '2026-12-24T20:00:00+00:00')",
        "INSERT INTO allocations (allocation_id, line_id, order_id, unit_id,"
        " exact_group, allocated_at, reservation_expires_at, allocated_by) VALUES"
        " ('AL-1', 'L-1', 'ORD-1', 'U-1', 1, '2026-12-24T08:30:00+00:00',"
        " '2026-12-25T08:30:00+00:00', 'tech-1')",
        "INSERT INTO issues (issue_id, order_id, hospital_id, issued_at, issued_by)"
        " VALUES ('ISS-1', 'ORD-1', 'H-1', '2026-12-24T09:00:00+00:00', 'tech-1')",
        "INSERT INTO transfusions (transfusion_id, unit_id, recipient_ref,"
        " hospital_id, order_id, issue_id, allocation_id, transfused_at, outcome,"
        " volume_ml, recorded_by) VALUES ('TF-1', 'U-1', 'PAT-1', 'H-1', 'ORD-1',"
        " 'ISS-1', 'AL-1', '2026-12-24T09:15:00+00:00', 'stopped', 120, 'nurse-1')"]:
        store.execute(sql)


def test_transfusion_linkage_must_match_patient_and_unit(store: Store,
        reactions: ReactionsStore) -> None:
    seed_transfusion_chain(store)
    reaction = reactions.report(make_report(transfusion_id="TF-1"), actor=ACTOR)
    assert reaction.transfusion_id == "TF-1"
    refused("transfusion_link_mismatch", lambda: reactions.report(
        make_report(reaction_id="RX-2", patient_ref="PAT-2",
                    transfusion_id="TF-1"), actor=ACTOR))


def report_febrile(reactions: ReactionsStore,
                   completed: tuple[str, ...] = ()) -> None:
    reactions.report(make_report(
        reaction_id="RX-2", unit_id="U-2", patient_ref="PAT-2",
        reaction_type=TransfusionReactionType.FEBRILE, evidence=(),
        alternative_cause=AlternativeCause.POSSIBLE, completed_tests=completed,
        post_vitals=VitalSigns(385, 120, 80, 90, 16, 98)), actor=ACTOR)


def test_list_reactions_filters(reactions: ReactionsStore) -> None:
    report_default(reactions)
    report_febrile(reactions)
    assert [r.reaction_id for r in reactions.list_reactions()] == ["RX-1", "RX-2"]
    assert [r.reaction_id for r in reactions.list_reactions(patient_ref="PAT-2")] == ["RX-2"]
    febrile = reactions.list_reactions(
        reaction_type=TransfusionReactionType.FEBRILE)
    assert [r.reaction_id for r in febrile] == ["RX-2"]
    assert febrile[0].grade is SeverityGrade.GRADE_1
    assert febrile[0].imputability is ImputabilityLevel.POSSIBLE




def test_complete_test_and_workup_view(reactions: ReactionsStore) -> None:
    report_default(reactions)
    view = reactions.workup("RX-1")
    assert view.grade.grade is SeverityGrade.GRADE_3
    assert view.imputability.level is ImputabilityLevel.DEFINITE
    assert view.workup.completion == Fraction(3, 13)
    assert "antibody_screen" in view.workup.missing
    assert view.discrimination is None
    assert view.deadlines.notify_by == ONSET + timedelta(hours=24)
    assert "fever" in view.delta.flags and "hypotension" in view.delta.flags
    item = reactions.complete_test(
        "RX-1", "antibody-screen", result="anti-K",
        completed_at=ONSET + timedelta(hours=3), actor=ACTOR)
    assert item.test_code == "antibody_screen" and item.result == "anti-K"
    assert reactions.workup("RX-1").workup.completion == Fraction(4, 13)
    refused("duplicate_workup_item", lambda: reactions.complete_test(
        "RX-1", "dat", completed_at=ONSET + timedelta(hours=4), actor=ACTOR))
    refused("unknown_workup_test", lambda: reactions.complete_test(
        "RX-1", "mri", completed_at=ONSET + timedelta(hours=4), actor=ACTOR))
    refused("completed_before_onset", lambda: reactions.complete_test(
        "RX-1", "eluate", completed_at=ONSET - timedelta(hours=1), actor=ACTOR))


def test_workup_discrimination_for_lung_reaction(reactions: ReactionsStore) -> None:
    reactions.report(make_report(
        reaction_type=TransfusionReactionType.TRALI, onset_minutes=120,
        evidence=("bilateral_infiltrates", "donor_antibody_positive", "bnp_normal",
                  "dyspnoea", "icu_admission"),
        completed_tests=()), actor=ACTOR)
    discrimination = reactions.workup("RX-1").discrimination
    assert discrimination is not None and discrimination.verdict == "trali"
    assert discrimination.trali_points > discrimination.taco_points


def test_summary_exact_rates_per_1000(reactions: ReactionsStore) -> None:
    report_default(reactions)
    report_febrile(reactions, completed=(
        "clerical_check", "unit_inspection", "repeat_group", "dat",
        "blood_culture_patient", "blood_culture_unit"))
    summary = reactions.summary(date(2026, 12, 1), date(2026, 12, 31),
                                units_transfused=4000)
    assert summary.total == 2 and summary.units_transfused == 4000
    assert summary.overall_rate_per_1000 == Fraction(1, 2)
    by_type = {row.key: row for row in summary.by_type}
    assert by_type["haemolytic_acute"].rate_per_1000 == Fraction(1, 4)
    assert by_type["febrile"].count == 1 and by_type["trali"].count == 0
    assert by_type["trali"].rate_per_1000 == Fraction(0, 1)
    by_grade = {row.key: row.count for row in summary.by_grade}
    assert by_grade == {"grade_1": 1, "grade_2": 0, "grade_3": 1, "grade_4": 0}
    assert summary.severe_count == 1 and summary.incomplete_count == 1
    empty = reactions.summary(date(2026, 11, 1), date(2026, 11, 30))
    assert empty.units_transfused == 0 and empty.overall_rate_per_1000 is None
    refused("negative_units_transfused", lambda: reactions.summary(
        date(2026, 12, 1), date(2026, 12, 31), units_transfused=-1))


def test_summary_denominator_defaults_to_transfusion_records(store: Store,
        reactions: ReactionsStore) -> None:
    seed_transfusion_chain(store)
    reactions.report(make_report(transfusion_id="TF-1"), actor=ACTOR)
    summary = reactions.summary(date(2026, 12, 1), date(2026, 12, 31))
    assert summary.units_transfused == 1 and summary.total == 1
    assert summary.overall_rate_per_1000 == Fraction(1000, 1)
