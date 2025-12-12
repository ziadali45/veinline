"""Recipient and transfusion domain validation."""

from dataclasses import replace
from datetime import datetime, timezone
from typing import TypeVar

import pytest

from conftest import refused
from veinline.blood import BloodGroup
from veinline.recipients import (
    Recipient,
    TransfusionOutcome,
    TransfusionRecord,
    validate_recipient,
    validate_transfusion,
)

AT = datetime(2026, 12, 24, 14, 0, tzinfo=timezone.utc)
NAIVE = datetime(2026, 12, 24, 14, 0)


RecordT = TypeVar("RecordT")


def _variant(base: RecordT, changes: dict[str, object]) -> RecordT:
    return replace(base, **changes)  # type: ignore[type-var]


def recipient(**changes: object) -> Recipient:
    return _variant(Recipient("PAT-77", BloodGroup.A_POS, AT, "nurse-1"), changes)


def transfusion(**changes: object) -> TransfusionRecord:
    return _variant(TransfusionRecord("TXN-U-1", "U-1", "PAT-77", "H-1", "ORD-1", "ISS-1",
                                      "AL-ORD-1-L1-1", AT, TransfusionOutcome.COMPLETED, 250,
                                      recorded_by="nurse-1"), changes)


def test_recipient_normalises_reference_and_antibodies() -> None:
    cleaned = validate_recipient(recipient(recipient_ref=" PAT-77 ", antibody_history=True,
                                           known_antibodies=(" K ", "Fya"), notes=" ward 4 "))
    assert cleaned.recipient_ref == "PAT-77"
    assert cleaned.known_antibodies == ("K", "Fya")
    assert cleaned.notes == "ward 4"


@pytest.mark.parametrize(("changes", "code"), [
    ({"recipient_ref": "pat 77!"}, "invalid_recipient_ref"),
    ({"registered_at": NAIVE}, "naive_datetime"),
    ({"registered_by": "  "}, "blank_registered_by"),
    ({"known_antibodies": ("K",)}, "antibody_history_inconsistent"),
    ({"antibody_history": True, "known_antibodies": ("Zz",)}, "unknown_antigen"),
    ({"antibody_history": True, "known_antibodies": ("K", "K")},
     "duplicate_antigen_requirement"),
])
def test_recipient_refusals(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_recipient(recipient(**changes)))


def test_transfusion_normalises_and_parses_outcome() -> None:
    cleaned = validate_transfusion(transfusion(notes=" uneventful "))
    assert cleaned.notes == "uneventful"
    assert TransfusionOutcome.parse("adverse-suspected") is TransfusionOutcome.ADVERSE_SUSPECTED
    refused("unknown_transfusion_outcome", lambda: TransfusionOutcome.parse("fine"))


@pytest.mark.parametrize(("changes", "code"), [
    ({"transfused_at": NAIVE}, "naive_datetime"),
    ({"volume_ml": 0}, "transfusion_volume_ml_out_of_range"),
    ({"volume_ml": 1001}, "transfusion_volume_ml_out_of_range"),
    ({"unit_id": "unit 1"}, "invalid_unit_id"),
    ({"recorded_by": ""}, "blank_recorded_by"),
    ({"outcome": TransfusionOutcome.STOPPED}, "outcome_notes_required"),
    ({"outcome": TransfusionOutcome.ADVERSE_SUSPECTED, "notes": " "},
     "outcome_notes_required"),
])
def test_transfusion_refusals(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: validate_transfusion(transfusion(**changes)))


def test_stopped_transfusion_with_reason_is_valid() -> None:
    record = transfusion(outcome=TransfusionOutcome.STOPPED, volume_ml=40,
                         notes="rigor at 40ml, unit returned to laboratory")
    assert validate_transfusion(record).volume_ml == 40
