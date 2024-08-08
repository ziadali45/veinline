"""Pure planning tests: derivation volumes, pooling, splitting, cryo."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from component_helpers import COLLECTED, PREPARED, make_unit, platelet_units
from conftest import refused
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit, DiscardReason, Units
from veinline.donations import DonationType
from veinline.preparation import (
    ComponentYield,
    Yields,
    plan_cryoprecipitate,
    plan_derivation,
    plan_pool,
    plan_split,
)

RC = ComponentType.RED_CELLS
PLS = ComponentType.PLASMA
PLT = ComponentType.PLATELETS
CRY = ComponentType.CRYOPRECIPITATE
WB = DonationType.WHOLE_BLOOD
Given = tuple[tuple[ComponentType, int], ...]
NEXT_DAY = PREPARED + timedelta(days=1)


def yields(*pairs: tuple[ComponentType, int]) -> Yields:
    return tuple(ComponentYield(kind, volume) for kind, volume in pairs)


def test_whole_blood_plan_arithmetic() -> None:
    plan = plan_derivation(WB, 450, BloodGroup.O_NEG, yields((RC, 280), (PLS, 250)))
    assert (plan.total_yield_ml, plan.additive_ml, plan.unaccounted_ml) == (530, 100, 20)
    assert plan.blood_group is BloodGroup.O_NEG


def test_processing_loss_boundary_is_exactly_75() -> None:
    plan = plan_derivation(WB, 450, BloodGroup.B_POS, yields((RC, 280), (PLS, 195)))
    assert plan.unaccounted_ml == 75
    refused(
        "processing_loss_too_high",
        lambda: plan_derivation(WB, 450, BloodGroup.B_POS, yields((RC, 280), (PLS, 194))),
    )


def test_zero_unaccounted_is_allowed() -> None:
    plan = plan_derivation(WB, 450, BloodGroup.AB_NEG, yields((RC, 290), (PLS, 260)))
    assert plan.unaccounted_ml == 0


@pytest.mark.parametrize("volume", [300, 350, 404])
def test_under_volume_whole_blood_yields_plasma_only(volume: int) -> None:
    plan = plan_derivation(WB, volume, BloodGroup.O_POS, yields((PLS, volume - 130)))
    assert plan.additive_ml == 0
    assert plan.unaccounted_ml == 130


def test_under_volume_plasma_ceiling() -> None:
    plan_derivation(WB, 404, BloodGroup.O_POS, yields((PLS, 304)))
    refused(
        "yield_exceeds_donation_volume",
        lambda: plan_derivation(WB, 404, BloodGroup.O_POS, yields((PLS, 305))),
    )


def test_full_volume_threshold_is_405() -> None:
    refused(
        "under_volume_donation",
        lambda: plan_derivation(WB, 404, BloodGroup.O_NEG, yields((RC, 240), (PLS, 200))),
    )
    plan = plan_derivation(WB, 405, BloodGroup.O_NEG, yields((RC, 250), (PLS, 220)))
    assert plan.unaccounted_ml == 35


@pytest.mark.parametrize(
    ("donation_type", "volume", "given", "unaccounted"),
    [
        (WB, 450, ((RC, 280), (PLS, 190), (PLT, 60)), 20),
        (DonationType.PLATELET_APHERESIS, 300, ((PLT, 280),), 20),
        (DonationType.PLATELET_APHERESIS, 620, ((PLT, 300), (PLT, 300)), 20),
        (DonationType.PLATELET_APHERESIS, 900, ((PLT, 300),) * 3, 0),
        (DonationType.PLASMA_APHERESIS, 600, ((PLS, 280), (PLS, 280)), 40),
        (DonationType.PLASMA_APHERESIS, 300, ((PLS, 280),), 20),
        (DonationType.DOUBLE_RED_CELLS, 380, ((RC, 280), (RC, 280)), 20),
        (DonationType.DOUBLE_RED_CELLS, 400, ((RC, 300), (RC, 280)), 20),
    ],
)
def test_derivation_plans(
    donation_type: DonationType, volume: int, given: Given, unaccounted: int
) -> None:
    plan = plan_derivation(donation_type, volume, BloodGroup.A_NEG, yields(*given))
    assert plan.unaccounted_ml == unaccounted


@pytest.mark.parametrize(
    ("donation_type", "volume", "given", "code"),
    [
        (DonationType.PLATELET_APHERESIS, 900, ((PLT, 250),) * 4, "missing_required_yield"),
        (DonationType.PLATELET_APHERESIS, 400, ((PLT, 300), (PLS, 250)), "missing_required_yield"),
        (DonationType.PLATELET_APHERESIS, 300, ((PLT, 149),), "yield_volume_out_of_range"),
        (DonationType.PLATELET_APHERESIS, 500, ((PLT, 401),), "yield_volume_out_of_range"),
        (DonationType.PLASMA_APHERESIS, 600, ((PLS, 199), (PLS, 280)), "yield_volume_out_of_range"),
        (DonationType.PLASMA_APHERESIS, 900, ((PLS, 250),) * 4, "missing_required_yield"),
        (DonationType.DOUBLE_RED_CELLS, 380, ((RC, 280),), "missing_required_yield"),
        (DonationType.DOUBLE_RED_CELLS, 380, ((RC, 280),) * 3, "missing_required_yield"),
        (
            DonationType.DOUBLE_RED_CELLS,
            299,
            ((RC, 250), (RC, 250)),
            "donation_volume_out_of_range",
        ),
        (DonationType.PLASMA_APHERESIS, 199, ((PLS, 200),), "donation_volume_out_of_range"),
        (WB, 450, (), "empty_yields"),
        (WB, 299, ((PLS, 180),), "donation_volume_out_of_range"),
        (WB, 551, ((RC, 300), (PLS, 300)), "donation_volume_out_of_range"),
        (WB, 450, ((RC, 280),), "missing_required_yield"),
        (WB, 450, ((PLS, 250),), "missing_required_yield"),
        (WB, 450, ((RC, 280), (RC, 280), (PLS, 200)), "missing_required_yield"),
        (WB, 450, ((RC, 280), (PLS, 180), (PLT, 50), (PLT, 50)), "duplicate_yield_type"),
        (WB, 450, ((RC, 280), (PLS, 200), (CRY, 15)), "yield_not_allowed"),
        (WB, 450, ((RC, 219), (PLS, 250)), "yield_volume_out_of_range"),
        (WB, 450, ((RC, 341), (PLS, 200)), "yield_volume_out_of_range"),
        (WB, 450, ((RC, 280), (PLS, 149)), "yield_volume_out_of_range"),
        (WB, 450, ((RC, 280), (PLS, 190), (PLT, 39)), "yield_volume_out_of_range"),
        (WB, 450, ((RC, 280), (PLS, 190), (PLT, 91)), "yield_volume_out_of_range"),
        (WB, 450, ((RC, 300), (PLS, 260)), "yield_exceeds_donation_volume"),
        (WB, 450, ((RC, 240), (PLS, 180)), "processing_loss_too_high"),
        (WB, 404, ((RC, 250), (PLS, 180)), "under_volume_donation"),
        (WB, 404, ((PLS, 180), (PLT, 50)), "under_volume_donation"),
        (WB, 404, ((RC, 250),), "under_volume_donation"),
    ],
)
def test_derivation_refusals(
    donation_type: DonationType, volume: int, given: Given, code: str
) -> None:
    refused(code, lambda: plan_derivation(donation_type, volume, BloodGroup.A_NEG, yields(*given)))


def test_pool_plan_volume_group_and_earliest_expiry() -> None:
    units = platelet_units(5)
    plan = plan_pool(units, NEXT_DAY)
    assert (plan.volume_ml, plan.blood_group) == (300, BloodGroup.A_POS)
    assert plan.collected_at == COLLECTED + timedelta(hours=1)
    assert plan.expires_at == COLLECTED + timedelta(hours=1, days=7)
    assert plan.parent_ids == tuple(unit.unit_id for unit in units)
    for count in (4, 6):
        at = NEXT_DAY
        assert plan_pool(platelet_units(count), at).volume_ml == 60 * count


def _pool_variant(**changes: object) -> Units:
    units = platelet_units(4)
    return (*units[:3], replace(units[3], **changes))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("units", "at", "code"),
    [
        (platelet_units(3), PREPARED, "pool_parent_count"),
        (platelet_units(7), PREPARED, "pool_parent_count"),
        ((*platelet_units(4)[:3], platelet_units(4)[0]), NEXT_DAY, "duplicate_pool_unit"),
        (
            _pool_variant(component_type=RC, volume_ml=60, donation_id="DON-9"),
            NEXT_DAY,
            "pool_not_platelets",
        ),
        (_pool_variant(status=ComponentStatus.AVAILABLE), NEXT_DAY, "pool_unit_not_quarantined"),
        (_pool_variant(volume_ml=101), NEXT_DAY, "pool_unit_too_large"),
        (_pool_variant(donation_id="DON-1"), NEXT_DAY, "pool_duplicate_donation"),
        (_pool_variant(blood_group=BloodGroup.B_POS), NEXT_DAY, "pool_abo_mismatch"),
        (_pool_variant(blood_group=BloodGroup.A_NEG), NEXT_DAY, "pool_rh_mismatch"),
        (platelet_units(4), COLLECTED, "processing_before_creation"),
        (platelet_units(4), COLLECTED + timedelta(days=8), "component_expired"),
    ],
)
def test_pool_refusals(units: Units, at: object, code: str) -> None:
    refused(code, lambda: plan_pool(units, at))  # type: ignore[arg-type]


def test_split_plan_inherits_status_and_expiry() -> None:
    unit = make_unit(status=ComponentStatus.AVAILABLE)
    plan = plan_split(unit, (135, 140), PREPARED)
    assert plan.status is ComponentStatus.AVAILABLE
    quarantined = plan_split(make_unit(), (90, 90, 90), PREPARED)
    assert quarantined.status is ComponentStatus.QUARANTINED
    plan_split(make_unit(), (125, 125), PREPARED)  # exactly 30 unaccounted
    plan_split(make_unit(), (137, 138), PREPARED)  # exactly the 5 ml loss
    platelets = make_unit(component_type=PLT, volume_ml=80)
    assert plan_split(platelets, (35, 40), PREPARED).volumes_ml == (35, 40)


@pytest.mark.parametrize(
    ("overrides", "volumes", "at", "code"),
    [
        ({}, (270,), PREPARED, "split_aliquot_count"),
        ({}, (60, 60, 60, 60, 30), PREPARED, "split_aliquot_count"),
        ({}, (49, 220), PREPARED, "aliquot_under_volume"),
        ({}, (140, 140), PREPARED, "split_exceeds_parent_volume"),
        ({}, (140, 136), PREPARED, "split_exceeds_parent_volume"),
        ({}, (100, 100), PREPARED, "split_volume_unaccounted"),
        ({}, (124, 125), PREPARED, "split_volume_unaccounted"),
        ({"component_type": PLS, "volume_ml": 250}, (49, 190), PREPARED, "aliquot_under_volume"),
        ({"component_type": PLT, "volume_ml": 80}, (29, 45), PREPARED, "aliquot_under_volume"),
        ({"component_type": CRY, "volume_ml": 15}, (7, 7), PREPARED, "split_not_supported"),
        ({"status": ComponentStatus.POOLED}, (135, 140), PREPARED, "invalid_component_transition"),
        ({}, (135, 140), COLLECTED, "processing_before_creation"),
        ({}, (135, 140), COLLECTED + timedelta(days=42), "component_expired"),
    ],
)
def test_split_refusals(
    overrides: dict[str, object], volumes: tuple[int, ...], at: object, code: str
) -> None:
    refused(code, lambda: plan_split(make_unit(**overrides), volumes, at))  # type: ignore[arg-type]


def frozen_plasma(**overrides: object) -> ComponentUnit:
    fields: dict[str, object] = {
        "component_type": PLS,
        "volume_ml": 250,
        "frozen_at": COLLECTED + timedelta(hours=6),
    }
    fields.update(overrides)
    return make_unit(**fields)


def test_cryo_plan_expiry_is_parent_capped() -> None:
    plan = plan_cryoprecipitate(frozen_plasma(), 15, COLLECTED + timedelta(days=30))
    assert plan.expires_at == COLLECTED + timedelta(days=365)


@pytest.mark.parametrize(
    ("unit", "volume", "at", "code"),
    [
        (make_unit(), 15, COLLECTED + timedelta(days=2), "cryo_parent_not_plasma"),
        (frozen_plasma(), 9, COLLECTED + timedelta(days=2), "cryo_volume_out_of_range"),
        (frozen_plasma(), 21, COLLECTED + timedelta(days=2), "cryo_volume_out_of_range"),
        (frozen_plasma(volume_ml=199), 15, COLLECTED + timedelta(days=2), "cryo_parent_too_small"),
        (
            make_unit(component_type=PLS, volume_ml=250),
            15,
            COLLECTED + timedelta(days=2),
            "cryo_parent_not_frozen",
        ),
        (
            frozen_plasma(thawed_at=COLLECTED + timedelta(days=1)),
            15,
            COLLECTED + timedelta(days=2),
            "cryo_parent_not_frozen",
        ),
        (
            frozen_plasma(status=ComponentStatus.DISCARDED, discard_reason=DiscardReason.CLOTTED),
            15,
            COLLECTED + timedelta(days=2),
            "invalid_component_transition",
        ),
        (frozen_plasma(), 15, COLLECTED + timedelta(hours=5), "processing_before_creation"),
        (frozen_plasma(), 15, COLLECTED + timedelta(days=365), "component_expired"),
    ],
)
def test_cryo_refusals(unit: ComponentUnit, volume: int, at: object, code: str) -> None:
    refused(code, lambda: plan_cryoprecipitate(unit, volume, at))  # type: ignore[arg-type]
