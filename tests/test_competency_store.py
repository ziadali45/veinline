"""Competency store: ledger rules, audit rows, derived answers."""

from __future__ import annotations

from datetime import date

import pytest

from competency_helpers import make_assessment, make_definition, make_staff, make_training
from conftest import refused
from veinline.competency import CompetencyArea
from veinline.competency_store import CompetencyStore
from veinline.store import Store

QUALITY = "quality-1"


@pytest.fixture()
def competency(store: Store) -> CompetencyStore:
    return CompetencyStore(store)


@pytest.fixture()
def seeded(competency: CompetencyStore) -> CompetencyStore:
    competency.define_competency(make_definition(validity_months=1), actor=QUALITY)
    competency.add_staff(make_staff(), actor=QUALITY)
    return competency


def test_define_and_staff_round_trip_with_audit(
        seeded: CompetencyStore, store: Store) -> None:
    assert seeded.get_definition("COMP-TEST").validity_months == 1
    assert seeded.find_staff_by_operator("tech-1") == make_staff()
    assert seeded.find_staff_by_operator("nobody") is None
    defined = store.audit_trail("competency_definition", "COMP-TEST")
    assert [(row["actor"], row["action"]) for row in defined] == [
        (QUALITY, "competency.define")]
    added = store.audit_trail("staff_member", "STF-1")
    assert "works as tech-1" in added[0]["detail"]


def test_duplicate_definition_title_and_operator_refused(seeded: CompetencyStore) -> None:
    refused("duplicate_competency", lambda: seeded.define_competency(
        make_definition(title="Another skill"), actor=QUALITY))
    refused("duplicate_competency_title", lambda: seeded.define_competency(
        make_definition("COMP-2", title="group and screen bench work"), actor=QUALITY))
    other_area = seeded.define_competency(
        make_definition("COMP-3", area=CompetencyArea.CLINICAL), actor=QUALITY)
    assert other_area.area is CompetencyArea.CLINICAL
    refused("duplicate_staff", lambda: seeded.add_staff(
        make_staff(operator_name="tech-2"), actor=QUALITY))
    refused("duplicate_operator_name", lambda: seeded.add_staff(
        make_staff("STF-2"), actor=QUALITY))
    refused("blank_actor", lambda: seeded.add_staff(make_staff("STF-3", "tech-3"), actor=" "))


def test_missing_records_report_not_found(seeded: CompetencyStore) -> None:
    refused("competency_not_found", lambda: seeded.get_definition("COMP-X"))
    refused("staff_not_found", lambda: seeded.get_staff("STF-X"))
    refused("staff_not_found", lambda: seeded.record_training(
        make_training(staff_id="STF-X"), actor=QUALITY))
    refused("competency_not_found", lambda: seeded.record_training(
        make_training(competency_id="COMP-X"), actor=QUALITY))


def test_training_day_recorded_once(seeded: CompetencyStore) -> None:
    seeded.record_training(make_training(), actor="lead-1")
    refused("duplicate_training", lambda: seeded.record_training(
        make_training(trained_on=date(2026, 2, 1)), actor="lead-1"))
    refused("duplicate_training_day", lambda: seeded.record_training(
        make_training("TRN-2"), actor="lead-1"))
    refresher = seeded.record_training(
        make_training("TRN-3", trained_on=date(2026, 6, 1)), actor="lead-1")
    assert [item.training_id for item in seeded.list_training(staff_id="STF-1")] == [
        "TRN-1", "TRN-3"]
    assert refresher.trained_on == date(2026, 6, 1)


def test_assessment_needs_training_and_another_assessor(
        seeded: CompetencyStore) -> None:
    refused("training_required_before_assessment", lambda: seeded.record_assessment(
        make_assessment(), actor="lead-1"))
    seeded.record_training(make_training(trained_on=date(2026, 2, 1)), actor="lead-1")
    refused("training_required_before_assessment", lambda: seeded.record_assessment(
        make_assessment(assessed_on=date(2026, 1, 31)), actor="lead-1"))
    refused("self_assessment", lambda: seeded.record_assessment(
        make_assessment(assessed_on=date(2026, 2, 2), assessor="tech-1"), actor=QUALITY))
    recorded = seeded.record_assessment(
        make_assessment(assessed_on=date(2026, 2, 2)), actor=QUALITY)
    assert recorded.assessor == "lead-1"
    refused("duplicate_assessment", lambda: seeded.record_assessment(
        make_assessment(assessed_on=date(2026, 2, 3)), actor=QUALITY))


def test_check_actor_exact_expiry_and_hook(seeded: CompetencyStore) -> None:
    seeded.record_training(make_training(), actor="lead-1")
    seeded.record_assessment(make_assessment(), actor="lead-1")  # due 2026-02-28
    assert seeded.check_actor("tech-1", CompetencyArea.TESTING, date(2026, 2, 28)).authorised
    lapsed = seeded.check_actor("tech-1", CompetencyArea.TESTING, date(2026, 3, 1))
    assert (lapsed.authorised, lapsed.reason_codes) == (False, ("expired:COMP-TEST",))
    assert seeded.require_competent("tech-1", CompetencyArea.TESTING, date(2026, 2, 1))
    refused("not_competent", lambda: seeded.require_competent(
        "tech-1", CompetencyArea.TESTING, date(2026, 3, 1)))
    refused("not_competent", lambda: seeded.require_competent(
        "ghost-1", CompetencyArea.TESTING, date(2026, 2, 1)))


def test_matrix_and_overdue_from_ledger(seeded: CompetencyStore) -> None:
    seeded.add_staff(make_staff("STF-2", "nurse-2", full_name="Nina Nurse"), actor=QUALITY)
    seeded.record_training(make_training(), actor="lead-1")
    seeded.record_assessment(make_assessment(), actor="lead-1")
    seeded.record_training(make_training("TRN-2", "STF-2", trained_on=date(2026, 1, 20)),
                           actor="lead-1")
    matrix = seeded.matrix(date(2026, 3, 5), within_days=30)
    assert matrix.counts["expired"] == 1
    assert matrix.counts["awaiting_assessment"] == 1
    assert seeded.matrix(date(2026, 3, 5), area=CompetencyArea.DISPATCH).rows[0].cells == ()
    chased = seeded.overdue(date(2026, 3, 5))
    assert [(cell.operator_name, cell.days_overdue) for cell in chased] == [
        ("tech-1", 5), ("nurse-2", 44)]
    assert [item.assessment_id for item in seeded.list_assessments()] == ["ASM-1"]
    assert [item.competency_id for item in seeded.list_definitions(
        area=CompetencyArea.TESTING)] == ["COMP-TEST"]
    assert [member.operator_name for member in seeded.list_staff()] == ["nurse-2", "tech-1"]
