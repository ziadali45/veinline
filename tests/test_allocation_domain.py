"""Unit selection policy: eligibility, exact-first, FEFO, shortfall."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import refused
from order_helpers import order_line
from veinline.allocation import (
    AllocationStatus,
    CandidateUnit,
    UnitAntigenResult,
    candidate_refusal,
    choose_units,
    rank_candidates,
    reservation_expiry,
    validate_antigen_result,
)
from veinline.blood import BloodGroup, ComponentType
from veinline.orders import Urgency

AT = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def candidate(
    unit_id: str,
    group: BloodGroup = BloodGroup.A_POS,
    *,
    expires_in: timedelta = 10 * DAY,
    component: ComponentType = ComponentType.RED_CELLS,
    **facts: object,
) -> CandidateUnit:
    return CandidateUnit(
        unit_id=unit_id,
        component_type=component,
        blood_group=group,
        expires_at=AT + expires_in,
        **facts,  # type: ignore[arg-type]
    )


def test_exact_group_before_substitute_then_fefo() -> None:
    line = order_line(patient_group=BloodGroup.A_POS, quantity=3)
    pool = (
        candidate("U-ONEG-SOON", BloodGroup.O_NEG, expires_in=2 * DAY),
        candidate("U-APOS-LATE", BloodGroup.A_POS, expires_in=20 * DAY),
        candidate("U-APOS-SOON", BloodGroup.A_POS, expires_in=5 * DAY),
        candidate("U-ANEG", BloodGroup.A_NEG, expires_in=3 * DAY),
    )
    ranked = rank_candidates(pool, line, at=AT)
    assert [unit.unit_id for unit in ranked] == [
        "U-APOS-SOON",
        "U-APOS-LATE",
        "U-ONEG-SOON",
        "U-ANEG",
    ]


def test_choose_units_marks_substitutes_and_shortfall() -> None:
    line = order_line(patient_group=BloodGroup.B_POS, quantity=3)
    pool = (candidate("U-BPOS", BloodGroup.B_POS), candidate("U-ONEG", BloodGroup.O_NEG))
    selection = choose_units(pool, line, quantity=3, at=AT)
    assert [unit.unit_id for unit in selection.chosen] == ["U-BPOS", "U-ONEG"]
    assert selection.substitutes == 1
    assert selection.shortfall == 1
    assert not selection.complete
    full = choose_units(pool, line, quantity=2, at=AT)
    assert full.complete and full.shortfall == 0


@pytest.mark.parametrize(
    ("unit", "line_flags", "refusal"),
    [
        (candidate("U-1", component=ComponentType.PLASMA), {}, "component_mismatch"),
        (candidate("U-1", expires_in=timedelta(0)), {}, "component_expired"),
        (candidate("U-1", BloodGroup.B_POS), {}, "group_incompatible"),
        (
            candidate("U-1", antigen_negative=frozenset({"c"})),
            {"required_antigens": ("K",)},
            "antigen_requirement_unmet",
        ),
        (candidate("U-1"), {"irradiated_required": True}, "irradiation_requirement_unmet"),
        (candidate("U-1"), {"washed_required": True}, "washing_requirement_unmet"),
        (
            candidate(
                "U-1",
                irradiated=True,
                washed=True,
                antigen_negative=frozenset({"K", "c"}),
            ),
            {
                "required_antigens": ("K",),
                "irradiated_required": True,
                "washed_required": True,
            },
            None,
        ),
    ],
)
def test_candidate_refusals(
    unit: CandidateUnit, line_flags: dict[str, object], refusal: str | None
) -> None:
    line = order_line(patient_group=BloodGroup.A_POS, **line_flags)
    assert candidate_refusal(unit, line, at=AT) == refusal


def test_plasma_selection_uses_plasma_compatibility() -> None:
    line = order_line(component=ComponentType.PLASMA, patient_group=BloodGroup.O_POS, quantity=1)
    pool = (
        candidate("U-AB", BloodGroup.AB_NEG, component=ComponentType.PLASMA),
        candidate("U-OPOS", BloodGroup.O_POS, component=ComponentType.PLASMA),
    )
    # Exact O+ first even though AB plasma is the universal donor.
    selection = choose_units(pool, line, quantity=2, at=AT)
    assert [unit.unit_id for unit in selection.chosen] == ["U-OPOS", "U-AB"]
    assert selection.substitutes == 1


def test_reservation_expiry_by_urgency() -> None:
    assert reservation_expiry(Urgency.EMERGENCY, AT) == AT + timedelta(hours=4)
    assert reservation_expiry(Urgency.ROUTINE, AT) == AT + timedelta(days=3)


def test_antigen_result_validation() -> None:
    result = validate_antigen_result(UnitAntigenResult("U-1", " K ", True, AT, " tech-1 "))
    assert (result.antigen, result.tested_by) == ("K", "tech-1")
    refused(
        "unknown_antigen",
        lambda: validate_antigen_result(UnitAntigenResult("U-1", "Kell", True, AT, "t")),
    )


def test_allocation_status_parse() -> None:
    assert AllocationStatus.parse("reserved").is_active_reservation
    assert not AllocationStatus.ISSUED.is_active_reservation
    refused("unknown_allocation_status", lambda: AllocationStatus.parse("held"))
