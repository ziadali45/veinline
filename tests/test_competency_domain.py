"""Competency domain: definitions, staff links, renewal arithmetic."""

from __future__ import annotations

from datetime import date

import pytest

from competency_helpers import make_assessment, make_definition, make_staff, make_training
from conftest import refused
from veinline.competency import (
    AssessmentMethod,
    AssessmentOutcome,
    CompetencyArea,
    add_months,
    renewal_due,
    validate_assessment,
    validate_definition,
    validate_staff_member,
    validate_training,
)


@pytest.mark.parametrize(("day", "months", "expected"), [
    (date(2026, 1, 31), 1, date(2026, 2, 28)),
    (date(2024, 1, 31), 1, date(2024, 2, 29)),
    (date(2024, 2, 29), 12, date(2025, 2, 28)),
    (date(2026, 3, 31), 1, date(2026, 4, 30)),
    (date(2026, 12, 15), 2, date(2027, 2, 15)),
    (date(2026, 6, 15), 0, date(2026, 6, 15)),
    (date(2026, 1, 31), 13, date(2027, 2, 28)),
])
def test_add_months_clamps_at_month_end(day: date, months: int, expected: date) -> None:
    assert add_months(day, months) == expected


def test_add_months_refuses_negative() -> None:
    refused("invalid_months", lambda: add_months(date(2026, 1, 1), -1))


def test_renewal_due_is_assessment_plus_validity() -> None:
    definition = make_definition(validity_months=6)
    assessed = make_assessment(assessed_on=date(2026, 8, 31))
    assert renewal_due(definition, assessed) == date(2027, 2, 28)


def test_definition_normalises_and_bounds_validity() -> None:
    cleaned = validate_definition(make_definition(" COMP-1 ", title="  Bench work "))
    assert (cleaned.competency_id, cleaned.title) == ("COMP-1", "Bench work")
    for months in (0, 61):
        refused("validity_months_out_of_range",
                lambda months=months: validate_definition(make_definition(validity_months=months)))
    refused("blank_title", lambda: validate_definition(make_definition(title="  ")))
    refused("invalid_competency_id", lambda: validate_definition(make_definition("bad id!")))


def test_staff_member_requires_operator_link() -> None:
    cleaned = validate_staff_member(make_staff(operator_name=" tech-9 ", job_title=" nurse "))
    assert (cleaned.operator_name, cleaned.job_title) == ("tech-9", "nurse")
    refused("blank_operator_name", lambda: validate_staff_member(make_staff(operator_name=" ")))
    refused("blank_full_name", lambda: validate_staff_member(make_staff(full_name="")))


def test_training_and_assessment_require_people_and_evidence() -> None:
    assert validate_training(make_training(notes=" shadowed ")).notes == "shadowed"
    refused("blank_trainer", lambda: validate_training(make_training(trainer=" ")))
    refused("blank_evidence", lambda: validate_assessment(make_assessment(evidence="")))
    refused("blank_assessor", lambda: validate_assessment(make_assessment(assessor=" ")))


def test_enum_spellings_parse() -> None:
    assert CompetencyArea.parse("components") is CompetencyArea.COMPONENTS
    assert AssessmentMethod.parse("simulation") is AssessmentMethod.SIMULATION
    assert AssessmentOutcome.parse("not-yet") is AssessmentOutcome.NOT_YET
    assert AssessmentOutcome.parse("not yet") is AssessmentOutcome.NOT_YET
    refused("unknown_competency_area", lambda: CompetencyArea.parse("pharmacy"))
    refused("unknown_assessment_outcome", lambda: AssessmentOutcome.parse("passed"))
