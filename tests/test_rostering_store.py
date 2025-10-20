"""Rostering store: audited plans, live re-judgement, summaries."""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction

import pytest

from conftest import ACTOR, refused
from rostering_helpers import make_bundle, make_short_bundle, moment
from veinline.competency import (
    AssessmentMethod,
    AssessmentOutcome,
    CompetencyArea,
    CompetencyAssessment,
    CompetencyDefinition,
    StaffMember,
    TrainingRecord,
)
from veinline.competency_store import CompetencyStore
from veinline.rostering import RosterAssignment, ShiftRequirement
from veinline.rostering_store import RosteringStore
from veinline.store import Store


def seed_competency(store: Store, *, validity_months: int = 12,
                    assessed_on: date = date(2026, 12, 2)) -> None:
    competency = CompetencyStore(store)
    competency.define_competency(CompetencyDefinition(
        "COMP-TEST", "Bench work", CompetencyArea.TESTING,
        AssessmentMethod.OBSERVATION, validity_months), actor=ACTOR)
    competency.add_staff(StaffMember("STF-1", "tech-1", "Tess Technician"), actor=ACTOR)
    competency.record_training(TrainingRecord(
        "TRN-1", "STF-1", "COMP-TEST", assessed_on - timedelta(days=1), "lead-1"), actor=ACTOR)
    competency.record_assessment(CompetencyAssessment(
        "ASM-1", "STF-1", "COMP-TEST", assessed_on, "lead-1",
        AssessmentOutcome.COMPETENT, "observed bench runs"), actor=ACTOR)


@pytest.fixture()
def rostering(store: Store) -> RosteringStore:
    return RosteringStore(store)


@pytest.fixture()
def seeded_store(store: Store) -> Store:
    seed_competency(store)
    return store


def test_plan_records_bundle_actor_and_audit(
        seeded_store: Store, rostering: RosteringStore) -> None:
    store = seeded_store
    assessment = rostering.plan_roster(make_bundle(), actor="planner-1", at=moment(24, 9, 30))
    assert assessment.evaluation.feasible
    assert assessment.evaluation.coverage == Fraction(1)
    loaded = rostering.load_bundle("ROS-1")
    assert loaded.roster.actor == "planner-1"
    assert loaded.roster.rules.max_weekly_minutes == 2880
    assert loaded.shifts[0].shift_id == "DAY-1"
    assert loaded.assignments[0].staff_id == "STF-1"
    actions = store.query("SELECT action FROM audit_log WHERE entity_type = 'roster'")
    assert [str(row[0]) for row in actions] == ["rostering.plan"]
    detail = store.scalar("SELECT detail FROM audit_log WHERE entity_type = 'roster'")
    assert isinstance(detail, str) and "coverage 1, feasible" in detail
    assert [item.roster_id for item in rostering.list_rosters()] == ["ROS-1"]


def test_infeasible_plan_still_records_with_violations(
        seeded_store: Store, rostering: RosteringStore) -> None:
    short = make_short_bundle()
    assessment = rostering.plan_roster(short, actor=ACTOR, at=moment(24, 9, 30))
    assert not assessment.evaluation.feasible
    assert assessment.evaluation.coverage == Fraction(1, 2)
    checked = rostering.check_roster("ROS-1")
    assert [item.code for item in checked.evaluation.violations] == ["understaffed"]
    summaries = rostering.summary()
    assert len(summaries) == 1 and not summaries[0].evaluation.feasible
    assert rostering.summary("ROS-1")[0].bundle.roster.roster_id == "ROS-1"


def test_expired_competency_is_judged_on_the_shift_date(
        store: Store, rostering: RosteringStore) -> None:
    seed_competency(store, validity_months=1, assessed_on=date(2026, 11, 15))
    assessment = rostering.plan_roster(make_bundle(), actor=ACTOR, at=moment(24, 9, 30))
    assert [item.code for item in assessment.evaluation.violations] == [
        "competency_expired"]
    CompetencyStore(store).record_assessment(CompetencyAssessment(
        "ASM-2", "STF-1", "COMP-TEST", date(2026, 12, 20), "lead-1",
        AssessmentOutcome.COMPETENT, "re-observed"), actor=ACTOR)
    assert rostering.check_roster("ROS-1").evaluation.feasible


def test_unknown_references_and_duplicates_record_nothing(
        seeded_store: Store, rostering: RosteringStore) -> None:
    ghost = make_bundle(assignments=(
        RosterAssignment("ROS-1", "DAY-1", "ROS-1-A001", "STF-9", "COMP-TEST"),))
    refused("staff_not_found", lambda: rostering.plan_roster(
        ghost, actor=ACTOR, at=moment(24, 9, 30)))
    unknown_skill = make_bundle(requirements=(
        ShiftRequirement("ROS-1", "DAY-1", "COMP-QC", 1),))
    refused("competency_not_found", lambda: rostering.plan_roster(
        unknown_skill, actor=ACTOR, at=moment(24, 9, 30)))
    assert rostering.list_rosters() == ()
    rostering.plan_roster(make_bundle(), actor=ACTOR, at=moment(24, 9, 30))
    refused("duplicate_roster", lambda: rostering.plan_roster(
        make_bundle(), actor=ACTOR, at=moment(24, 9, 30)))
    refused("roster_not_found", lambda: rostering.check_roster("ROS-9"))
    refused("blank_actor", lambda: rostering.plan_roster(
        make_bundle(), actor="  ", at=moment(24, 9, 30)))
