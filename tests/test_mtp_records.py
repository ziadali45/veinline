"""MTP activation and pack-issue record validation."""

from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import NOW, refused
from veinline import mtp


def activation(**changes: object) -> mtp.Activation:
    values: dict[str, object] = {
        "activation_id": "MTP-1", "patient_ref": "PAT-1",
        "mechanism": mtp.Mechanism.PENETRATING, "systolic_bp": 80, "heart_rate": 130,
        "fast_positive": True, "abc_score": 4, "shock_index": Fraction(13, 8),
        "status": mtp.ActivationStatus.ACTIVE, "activated_at": NOW,
        "activated_by": "nurse-1"}
    values.update(changes)
    return mtp.Activation(**values)  # type: ignore[arg-type]


def pack(**changes: object) -> mtp.PackIssue:
    values: dict[str, object] = {
        "pack_id": "MTP-1-P1", "activation_id": "MTP-1", "pack_number": 1,
        "issued_at": NOW, "issued_by": "nurse-1", "rbc_issued": 6, "plasma_issued": 6,
        "platelet_doses_issued": 1, "rbc_transfused": 5, "plasma_transfused": 6,
        "platelet_doses_transfused": 1, "rbc_returned": 1}
    values.update(changes)
    return mtp.PackIssue(**values)  # type: ignore[arg-type]


def test_valid_records_normalise() -> None:
    assert mtp.validate_activation(activation(notes="  theatre 2 ")).notes == "theatre 2"
    assert mtp.validate_pack_issue(pack()).rbc_returned == 1


def test_activation_score_must_match_vitals() -> None:
    refused("inconsistent_activation_score",
            lambda: mtp.validate_activation(activation(abc_score=3)))
    refused("inconsistent_activation_score",
            lambda: mtp.validate_activation(activation(shock_index=Fraction(1))))


def test_deactivation_before_activation_refused() -> None:
    early = NOW - timedelta(minutes=1)
    refused("deactivation_before_activation",
            lambda: mtp.validate_activation(activation(deactivated_at=early)))
    naive = datetime(2026, 12, 24, 10, 0)
    refused("naive_datetime", lambda: mtp.validate_activation(activation(activated_at=naive)))
    aware = NOW.astimezone(timezone.utc)
    assert mtp.validate_activation(activation(deactivated_at=aware)).deactivated_at == aware


def test_pack_accounting_cannot_exceed_issued() -> None:
    refused("pack_accounting_exceeds_issued",
            lambda: mtp.validate_pack_issue(pack(rbc_transfused=6)))  # 6 + 1 returned > 6
    refused("pack_accounting_exceeds_issued",
            lambda: mtp.validate_pack_issue(pack(platelet_doses_wasted=1)))
    refused("empty_pack_issue", lambda: mtp.validate_pack_issue(pack(
        rbc_issued=0, plasma_issued=0, platelet_doses_issued=0, rbc_transfused=0,
        plasma_transfused=0, platelet_doses_transfused=0, rbc_returned=0)))
    refused("red_cells_wasted_out_of_range",
            lambda: mtp.validate_pack_issue(pack(rbc_wasted=-1)))
