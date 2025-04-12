"""Patient and course persistence: audit, duplicates, plan arithmetic."""

from __future__ import annotations

from fractions import Fraction

import pytest

from conftest import ACTOR, refused
from therapeutic_helpers import PATIENT, make_course, make_patient, seed_patient_course
from veinline import therapeutic as th
from veinline.store import Store
from veinline.therapeutic_store import TherapeuticStore


@pytest.fixture()
def therapeutic(store: Store) -> TherapeuticStore:
    return TherapeuticStore(store)


@pytest.fixture()
def with_patient(therapeutic: TherapeuticStore) -> TherapeuticStore:
    therapeutic.register_patient(PATIENT, actor=ACTOR)
    return therapeutic


def test_register_and_list_patients(therapeutic: TherapeuticStore) -> None:
    stored = therapeutic.register_patient(make_patient(registered_by="ignored"), actor=ACTOR)
    assert stored.registered_by == ACTOR and stored.haematocrit == Fraction(2, 5)
    assert therapeutic.get_patient("TP-1") == stored  # fraction round-trips exactly
    therapeutic.register_patient(
        make_patient("TP-2", diagnosis=th.DiagnosisCategory.RENAL), actor=ACTOR)
    assert [p.patient_ref for p in therapeutic.list_patients()] == ["TP-1", "TP-2"]
    renal = therapeutic.list_patients(diagnosis=th.DiagnosisCategory.RENAL)
    assert [p.patient_ref for p in renal] == ["TP-2"]
    refused("duplicate_patient", lambda: therapeutic.register_patient(PATIENT, actor=ACTOR))
    refused("patient_not_found", lambda: therapeutic.get_patient("TP-9"))
    refused("blank_actor", lambda: therapeutic.register_patient(make_patient("TP-3"), actor=" "))


def test_add_course_plan_and_listing(with_patient: TherapeuticStore) -> None:
    therapeutic = with_patient
    plan = therapeutic.add_course(make_course(created_by="ignored"), actor=ACTOR)
    assert plan.course.created_by == ACTOR
    assert plan.prescription.target_ml == 4410  # 1.5 x 2940ml plasma volume
    assert (plan.requirement.units, plan.requirement.supplied_ml) == (9, 4500)
    assert therapeutic.course_plan("CRS-1") == plan
    assert [c.course_id for c in therapeutic.list_courses(patient_ref="TP-1")] == ["CRS-1"]
    active = therapeutic.list_courses(status=th.CourseStatus.ACTIVE,
                                      procedure=th.TherapeuticProcedure.PLASMA_EXCHANGE)
    assert len(active) == 1
    refused("duplicate_course", lambda: therapeutic.add_course(make_course(), actor=ACTOR))
    refused("course_not_found", lambda: therapeutic.get_course("CRS-9"))
    refused("patient_not_found", lambda: therapeutic.list_courses(patient_ref="TP-9"))


def test_add_course_refusals(therapeutic: TherapeuticStore) -> None:
    refused("patient_not_found", lambda: therapeutic.add_course(make_course(), actor=ACTOR))
    therapeutic.register_patient(PATIENT, actor=ACTOR)
    refused("course_must_start_active", lambda: therapeutic.add_course(
        make_course(status=th.CourseStatus.COMPLETED), actor=ACTOR))
    refused("plasma_volumes_out_of_range", lambda: therapeutic.add_course(
        make_course(plasma_volumes=Fraction(3)), actor=ACTOR))
    refused("replacement_not_applicable", lambda: therapeutic.add_course(
        make_course(replacement_kind=th.ReplacementKind.RED_CELLS), actor=ACTOR))
    assert therapeutic.list_courses() == ()


def test_red_cell_course_requirement(with_patient: TherapeuticStore) -> None:
    therapeutic = with_patient
    course = make_course(procedure=th.TherapeuticProcedure.RED_CELL_EXCHANGE,
                         replacement_kind=th.ReplacementKind.RED_CELLS,
                         fraction_remaining=Fraction(3, 10))
    plan = therapeutic.add_course(course, actor=ACTOR)
    assert plan.prescription.target_ml == 2360
    assert (plan.requirement.units, plan.requirement.supplied_ml) == (14, 2520)


def test_patient_and_course_are_audited(store: Store) -> None:
    seed_patient_course(store)
    rows = store.query("SELECT action, entity_id, actor FROM audit_log ORDER BY audit_id")
    actions = [(row["action"], row["entity_id"]) for row in rows]
    assert ("therapeutic_patient.add", "TP-1") in actions
    assert ("therapeutic_course.add", "CRS-1") in actions
    assert all(row["actor"] == ACTOR for row in rows)
