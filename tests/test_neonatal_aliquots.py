"""Aliquot split plans, opened-expiry shortening, and suitability."""

from __future__ import annotations

from datetime import date, timedelta

from conftest import NOW, refused
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit
from veinline.neonatal import (
    NeonatalPatient,
    NeonatalRequirements,
    UnitFacts,
    aliquot_expiry,
    max_aliquots,
    neonatal_refusal,
    plan_aliquots,
    rank_suitable,
    validate_neonatal_order,
)

RC = ComponentType.RED_CELLS
BABY = NeonatalPatient("BABY-1", BloodGroup.O_NEG, date(2026, 12, 20), 2500, NOW, "nurse-1")
STRICT = NeonatalRequirements(irradiated=True, cmv_negative=True, max_age_days=7,
                              required_antigens=("K",))
ORDER = validate_neonatal_order(BABY, RC, STRICT, at=NOW, aliquot_count=4)


def parent(volume: int = 170, status: ComponentStatus = ComponentStatus.AVAILABLE,
           component: ComponentType = RC) -> ComponentUnit:
    return ComponentUnit("U-1", "DON-1", None, component, BloodGroup.O_NEG, status, volume,
                         NOW - timedelta(days=3), NOW + timedelta(days=30), NOW - timedelta(days=3),
                         irradiated_at=NOW - timedelta(days=1))


def facts(**overrides: object) -> UnitFacts:
    base = UnitFacts("U-1", RC, BloodGroup.O_NEG, ComponentStatus.AVAILABLE, 170,
                     NOW - timedelta(days=3), NOW + timedelta(days=30), irradiated=True,
                     cmv_negative=True, antigen_negative=frozenset({"K"}), donor_id="D-1")
    return UnitFacts(**{**base.__dict__, **overrides})  # type: ignore[arg-type]


def test_plan_aliquots_closed_system_keeps_parent_expiry() -> None:
    plan = plan_aliquots(parent(), aliquot_ml=38, count=4, at=NOW)
    assert plan.volumes_ml == (38, 38, 38, 38) and plan.total_ml == 152
    assert plan.remainder_ml == 13 and plan.expires_at == NOW + timedelta(days=30)
    assert plan.dedicated and plan.closed_system


def test_open_system_shortens_expiry_by_component() -> None:
    opened = plan_aliquots(parent(), aliquot_ml=38, count=4, at=NOW, closed_system=False)
    assert opened.expires_at == NOW + timedelta(hours=24)
    platelets = parent(60, component=ComponentType.PLATELETS)
    assert aliquot_expiry(platelets, at=NOW, closed_system=False) == NOW + timedelta(hours=4)
    near = parent()
    soon = ComponentUnit(**{**near.__dict__, "expires_at": NOW + timedelta(hours=2)})
    assert aliquot_expiry(soon, at=NOW, closed_system=False) == NOW + timedelta(hours=2)


def test_plan_aliquots_refusals() -> None:
    refused("unit_not_available", lambda: plan_aliquots(
        parent(status=ComponentStatus.RESERVED), aliquot_ml=38, count=4, at=NOW))
    refused("aliquot_set_exceeds_parent",
            lambda: plan_aliquots(parent(150), aliquot_ml=38, count=4, at=NOW))
    refused("aliquot_remainder_too_large",
            lambda: plan_aliquots(parent(280), aliquot_ml=38, count=4, at=NOW))
    refused("aliquot_under_volume",
            lambda: plan_aliquots(parent(), aliquot_ml=4, count=4, at=NOW))
    refused("aliquot_count_out_of_range",
            lambda: plan_aliquots(parent(), aliquot_ml=38, count=9, at=NOW))
    assert max_aliquots(280, 38) == 7 and max_aliquots(20, 38) == 0
    assert max_aliquots(2000, 10) == 8  # set cap, not volume, binds


def test_suitability_refusal_codes() -> None:
    assert neonatal_refusal(BABY, ORDER, facts(), at=NOW) is None
    cases = [
        ({"component_type": ComponentType.PLASMA}, "component_mismatch"),
        ({"status": ComponentStatus.QUARANTINED}, "unit_not_available"),
        ({"expires_at": NOW}, "component_expired"),
        ({"blood_group": BloodGroup.A_POS}, "group_incompatible"),
        ({"irradiated": False}, "irradiation_requirement_unmet"),
        ({"cmv_negative": None}, "cmv_requirement_unmet"),
        ({"cmv_negative": False}, "cmv_requirement_unmet"),
        ({"collected_at": NOW - timedelta(days=7, seconds=1)}, "unit_too_old"),
        ({"antigen_negative": frozenset()}, "antigen_requirement_unmet"),
        ({"volume_ml": 150}, "aliquot_set_exceeds_parent"),
        ({"volume_ml": 280}, "aliquot_remainder_too_large"),
    ]
    for overrides, code in cases:
        assert neonatal_refusal(BABY, ORDER, facts(**overrides), at=NOW) == code, overrides
    # Collected exactly max_age_days ago is still fresh.
    edge = facts(collected_at=NOW - timedelta(days=7))
    assert neonatal_refusal(BABY, ORDER, edge, at=NOW) is None


def test_rank_suitable_exact_group_then_fefo() -> None:
    baby = NeonatalPatient("BABY-2", BloodGroup.A_POS, date(2026, 12, 20), 2500, NOW, "n-1")
    order = validate_neonatal_order(baby, RC, STRICT, at=NOW, aliquot_count=4)
    substitute = facts(unit_id="U-2", expires_at=NOW + timedelta(days=5))
    exact_late = facts(unit_id="U-3", blood_group=BloodGroup.A_POS,
                       expires_at=NOW + timedelta(days=9))
    exact_early = facts(unit_id="U-4", blood_group=BloodGroup.A_POS,
                        expires_at=NOW + timedelta(days=6))
    ranked = rank_suitable(baby, order, (exact_late, substitute, exact_early), at=NOW)
    assert [unit.unit_id for unit in ranked] == ["U-4", "U-3", "U-2"]
    refused_unit = facts(unit_id="U-5", cmv_negative=False)
    assert rank_suitable(BABY, ORDER, (refused_unit,), at=NOW) == ()
