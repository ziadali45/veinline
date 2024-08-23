"""Domain tests: crossmatch validity, refusals, and electronic issue."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.crossmatch import (
    CROSSMATCH_VALIDITY_HOURS,
    CrossmatchMethod,
    CrossmatchRecord,
    CrossmatchResult,
    ElectronicIssueFacts,
    crossmatch_expiry,
    crossmatch_refusal,
    crossmatch_valid_at,
    electronic_issue_refusal,
    requires_crossmatch,
    validate_crossmatch,
)

PERFORMED = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
EXPIRES = PERFORMED + timedelta(hours=72)
NOW = PERFORMED + timedelta(hours=2)
SECOND = timedelta(seconds=1)
UNIT_EXPIRY = datetime(2027, 1, 20, 8, 0, tzinfo=timezone.utc)


def make_record(
    *,
    crossmatch_id: str = "XM-1",
    allocation_id: str = "ALLOC-1",
    unit_id: str = "U-1",
    patient_ref: str = "PAT-1",
    method: CrossmatchMethod = CrossmatchMethod.SEROLOGICAL,
    result: CrossmatchResult = CrossmatchResult.COMPATIBLE,
    performed_at: datetime = PERFORMED,
    expires_at: datetime | None = None,
    performed_by: str = "tech-1",
    notes: str = "",
) -> CrossmatchRecord:
    if expires_at is None:
        expires_at = performed_at + timedelta(hours=CROSSMATCH_VALIDITY_HOURS)
    return CrossmatchRecord(
        crossmatch_id=crossmatch_id,
        allocation_id=allocation_id,
        unit_id=unit_id,
        patient_ref=patient_ref,
        method=method,
        result=result,
        performed_at=performed_at,
        expires_at=expires_at,
        performed_by=performed_by,
        notes=notes,
    )


def make_facts(
    *,
    component_type: ComponentType = ComponentType.RED_CELLS,
    unit_group: BloodGroup = BloodGroup.O_NEG,
    patient_group: BloodGroup = BloodGroup.AB_POS,
    antibody_screen_negative: bool = True,
    patient_group_confirmed: bool = True,
    unit_expires_at: datetime = UNIT_EXPIRY,
) -> ElectronicIssueFacts:
    return ElectronicIssueFacts(
        component_type=component_type,
        unit_group=unit_group,
        patient_group=patient_group,
        antibody_screen_negative=antibody_screen_negative,
        patient_group_confirmed=patient_group_confirmed,
        unit_expires_at=unit_expires_at,
    )


def test_enum_parsing() -> None:
    assert CrossmatchMethod.parse("serological") is CrossmatchMethod.SEROLOGICAL
    assert CrossmatchMethod.parse(" ELECTRONIC ") is CrossmatchMethod.ELECTRONIC
    assert CrossmatchResult.parse("Compatible") is CrossmatchResult.COMPATIBLE
    assert CrossmatchResult.parse("incompatible") is CrossmatchResult.INCOMPATIBLE
    assert CrossmatchResult.parse("inconclusive") is CrossmatchResult.INCONCLUSIVE
    refused("unknown_crossmatch_method", lambda: CrossmatchMethod.parse("manual"))
    refused("unknown_crossmatch_result", lambda: CrossmatchResult.parse("weak_positive"))


def test_expiry_arithmetic() -> None:
    assert crossmatch_expiry(PERFORMED) == datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)
    # The window crosses month and year boundaries by plain addition.
    new_year = datetime(2026, 12, 30, 23, 30, tzinfo=timezone.utc)
    assert crossmatch_expiry(new_year) == datetime(2027, 1, 2, 23, 30, tzinfo=timezone.utc)
    plus_two = timezone(timedelta(hours=2))
    local = PERFORMED.astimezone(plus_two)
    assert crossmatch_expiry(local) == EXPIRES
    assert crossmatch_expiry(local).utcoffset() == timedelta(hours=2)
    refused("naive_datetime", lambda: crossmatch_expiry(datetime(2026, 12, 24, 8, 0)))


def test_validate_normalises_text_fields() -> None:
    raw = make_record(
        crossmatch_id="  XM-9 ",
        allocation_id=" ALLOC-9",
        unit_id="U-9  ",
        patient_ref="  PAT-9 ",
        performed_by=" tech-2 ",
        notes="  weak reaction, repeat sample taken  ",
    )
    cleaned = validate_crossmatch(raw, now=NOW)
    assert (cleaned.crossmatch_id, cleaned.allocation_id, cleaned.unit_id) == (
        "XM-9",
        "ALLOC-9",
        "U-9",
    )
    assert cleaned.patient_ref == "PAT-9"
    assert cleaned.performed_by == "tech-2"
    assert cleaned.notes == "weak reaction, repeat sample taken"
    assert raw.crossmatch_id == "  XM-9 "  # the original record is untouched
    assert validate_crossmatch(make_record(notes="   "), now=NOW).notes == ""


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"crossmatch_id": "bad id!"}, "invalid_crossmatch_id"),
        ({"allocation_id": ""}, "invalid_allocation_id"),
        ({"unit_id": "U 1"}, "invalid_unit_id"),
        ({"patient_ref": "   "}, "blank_patient_ref"),
        ({"performed_by": ""}, "blank_performed_by"),
    ],
)
def test_validate_refuses_unusable_labels(overrides: dict[str, str], code: str) -> None:
    refused(code, lambda: validate_crossmatch(make_record(**overrides), now=NOW))


def test_validate_timing_and_expiry_rules() -> None:
    # Performed exactly at ``now`` is not in the future.
    assert validate_crossmatch(make_record(), now=PERFORMED).performed_at == PERFORMED
    refused(
        "crossmatch_in_future",
        lambda: validate_crossmatch(make_record(), now=PERFORMED - SECOND),
    )
    for wrong_expiry in (EXPIRES + timedelta(hours=1), EXPIRES - SECOND, PERFORMED):
        record = make_record(expires_at=wrong_expiry)
        refused(
            "crossmatch_expiry_mismatch",
            lambda record=record: validate_crossmatch(record, now=NOW),
        )


def test_validate_method_result_combinations() -> None:
    electronic = {"method": CrossmatchMethod.ELECTRONIC}
    refused(
        "electronic_crossmatch_inconclusive",
        lambda: validate_crossmatch(
            make_record(result=CrossmatchResult.INCONCLUSIVE, **electronic), now=NOW
        ),
    )
    # A bench test may legitimately be inconclusive; electronic issue
    # may still record a compatible or incompatible rule outcome.
    bench = make_record(result=CrossmatchResult.INCONCLUSIVE)
    assert validate_crossmatch(bench, now=NOW).result is CrossmatchResult.INCONCLUSIVE
    for outcome in (CrossmatchResult.COMPATIBLE, CrossmatchResult.INCOMPATIBLE):
        record = make_record(result=outcome, **electronic)
        assert validate_crossmatch(record, now=NOW).result is outcome


def test_validate_refuses_naive_datetimes() -> None:
    naive = datetime(2026, 12, 24, 8, 0)
    refused(
        "naive_datetime",
        lambda: validate_crossmatch(make_record(performed_at=naive), now=NOW),
    )
    refused(
        "naive_datetime",
        lambda: validate_crossmatch(make_record(expires_at=naive), now=NOW),
    )
    refused("naive_datetime", lambda: validate_crossmatch(make_record(), now=naive))


def test_valid_at_window_boundaries() -> None:
    record = make_record()
    assert crossmatch_valid_at(record, PERFORMED) is True
    assert crossmatch_valid_at(record, NOW) is True
    assert crossmatch_valid_at(record, EXPIRES - SECOND) is True
    assert crossmatch_valid_at(record, EXPIRES) is False
    assert crossmatch_valid_at(record, EXPIRES + timedelta(days=1)) is False
    assert crossmatch_valid_at(record, PERFORMED - SECOND) is False


@pytest.mark.parametrize("result", [CrossmatchResult.INCOMPATIBLE, CrossmatchResult.INCONCLUSIVE])
def test_valid_at_rejects_noncompatible_results(result: CrossmatchResult) -> None:
    assert crossmatch_valid_at(make_record(result=result), NOW) is False
    refused(
        "naive_datetime",
        lambda: crossmatch_valid_at(make_record(), datetime(2026, 12, 24, 10, 0)),
    )


def test_refusal_none_inside_window() -> None:
    record = make_record()
    for moment in (PERFORMED, NOW, EXPIRES - SECOND):
        assert crossmatch_refusal(record, patient_ref="PAT-1", unit_id="U-1", at=moment) is None


@pytest.mark.parametrize(
    ("record", "patient_ref", "unit_id", "at", "code"),
    [
        (make_record(), "PAT-1", "U-2", NOW, "crossmatch_unit_mismatch"),
        (make_record(), "PAT-2", "U-1", NOW, "crossmatch_patient_mismatch"),
        (
            make_record(result=CrossmatchResult.INCOMPATIBLE),
            "PAT-1",
            "U-1",
            NOW,
            "crossmatch_incompatible",
        ),
        (
            make_record(result=CrossmatchResult.INCONCLUSIVE),
            "PAT-1",
            "U-1",
            NOW,
            "crossmatch_inconclusive",
        ),
        (make_record(), "PAT-1", "U-1", PERFORMED - SECOND, "crossmatch_not_yet_performed"),
        (make_record(), "PAT-1", "U-1", EXPIRES, "crossmatch_expired"),
        (make_record(), "PAT-1", "U-1", EXPIRES + timedelta(hours=5), "crossmatch_expired"),
    ],
)
def test_refusal_codes(
    record: CrossmatchRecord, patient_ref: str, unit_id: str, at: datetime, code: str
) -> None:
    assert crossmatch_refusal(record, patient_ref=patient_ref, unit_id=unit_id, at=at) == code


def test_refusal_check_order() -> None:
    stale_incompatible = make_record(result=CrossmatchResult.INCOMPATIBLE)
    after_expiry = EXPIRES + timedelta(days=2)
    # Wrong unit masks every other problem, wrong patient masks the rest.
    assert (
        crossmatch_refusal(stale_incompatible, patient_ref="PAT-2", unit_id="U-2", at=after_expiry)
        == "crossmatch_unit_mismatch"
    )
    assert (
        crossmatch_refusal(stale_incompatible, patient_ref="PAT-2", unit_id="U-1", at=after_expiry)
        == "crossmatch_patient_mismatch"
    )
    # A bad result is reported even outside the validity window.
    assert (
        crossmatch_refusal(stale_incompatible, patient_ref="PAT-1", unit_id="U-1", at=after_expiry)
        == "crossmatch_incompatible"
    )
    early_inconclusive = make_record(result=CrossmatchResult.INCONCLUSIVE)
    assert (
        crossmatch_refusal(
            early_inconclusive, patient_ref="PAT-1", unit_id="U-1", at=PERFORMED - SECOND
        )
        == "crossmatch_inconclusive"
    )
    refused(
        "naive_datetime",
        lambda: crossmatch_refusal(
            make_record(), patient_ref="PAT-1", unit_id="U-1", at=datetime(2026, 12, 24)
        ),
    )


@pytest.mark.parametrize(
    ("component", "expected"),
    [
        (ComponentType.RED_CELLS, True),
        (ComponentType.WHOLE_BLOOD, True),
        (ComponentType.PLASMA, False),
        (ComponentType.PLATELETS, False),
        (ComponentType.CRYOPRECIPITATE, False),
    ],
)
def test_requires_crossmatch(component: ComponentType, expected: bool) -> None:
    assert requires_crossmatch(component) is expected


def test_electronic_issue_happy_paths() -> None:
    # AB+ patient, O- unit: the universal red-cell pairing.
    assert electronic_issue_refusal(make_facts(), at=NOW) is None
    whole_blood = make_facts(
        component_type=ComponentType.WHOLE_BLOOD,
        unit_group=BloodGroup.A_NEG,
        patient_group=BloodGroup.A_POS,
    )
    assert electronic_issue_refusal(whole_blood, at=UNIT_EXPIRY - SECOND) is None
    same_group = make_facts(unit_group=BloodGroup.B_POS, patient_group=BloodGroup.B_POS)
    assert electronic_issue_refusal(same_group, at=NOW) is None


@pytest.mark.parametrize(
    "component",
    [ComponentType.PLASMA, ComponentType.PLATELETS, ComponentType.CRYOPRECIPITATE],
)
def test_electronic_issue_refuses_non_red_cell_components(component: ComponentType) -> None:
    facts = make_facts(component_type=component)
    assert electronic_issue_refusal(facts, at=NOW) == "electronic_issue_component"


@pytest.mark.parametrize(
    ("overrides", "at", "code"),
    [
        ({}, UNIT_EXPIRY, "component_expired"),
        ({}, UNIT_EXPIRY + timedelta(days=1), "component_expired"),
        (
            {"unit_group": BloodGroup.A_POS, "patient_group": BloodGroup.O_NEG},
            NOW,
            "group_incompatible",
        ),
        # Rh-positive cells for an Rh-negative patient of the same ABO group.
        (
            {"unit_group": BloodGroup.A_POS, "patient_group": BloodGroup.A_NEG},
            NOW,
            "group_incompatible",
        ),
        ({"antibody_screen_negative": False}, NOW, "antibody_screen_not_negative"),
        ({"patient_group_confirmed": False}, NOW, "patient_group_unconfirmed"),
    ],
)
def test_electronic_issue_refusal_codes(
    overrides: dict[str, object], at: datetime, code: str
) -> None:
    assert electronic_issue_refusal(make_facts(**overrides), at=at) == code


def test_electronic_issue_check_order() -> None:
    plasma_expired = make_facts(component_type=ComponentType.PLASMA)
    assert electronic_issue_refusal(plasma_expired, at=UNIT_EXPIRY) == "electronic_issue_component"
    expired_incompatible = make_facts(unit_group=BloodGroup.A_POS, patient_group=BloodGroup.O_NEG)
    assert electronic_issue_refusal(expired_incompatible, at=UNIT_EXPIRY) == "component_expired"
    incompatible_unscreened = make_facts(
        unit_group=BloodGroup.B_POS,
        patient_group=BloodGroup.O_POS,
        antibody_screen_negative=False,
        patient_group_confirmed=False,
    )
    assert electronic_issue_refusal(incompatible_unscreened, at=NOW) == "group_incompatible"
    unscreened_unconfirmed = make_facts(
        antibody_screen_negative=False, patient_group_confirmed=False
    )
    assert (
        electronic_issue_refusal(unscreened_unconfirmed, at=NOW) == "antibody_screen_not_negative"
    )


def test_electronic_issue_refuses_naive_datetimes() -> None:
    refused(
        "naive_datetime",
        lambda: electronic_issue_refusal(make_facts(), at=datetime(2026, 12, 24, 10, 0)),
    )
    naive_expiry = make_facts(unit_expires_at=datetime(2027, 1, 20, 8, 0))
    refused("naive_datetime", lambda: electronic_issue_refusal(naive_expiry, at=NOW))
