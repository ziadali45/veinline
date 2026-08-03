"""Modification domain: matrix, exact expiry, aliquots, lifecycle."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from veinline import modification as md
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit
from veinline.errors import VeinlineError

COLLECTED = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)
REQUESTED = COLLECTED + timedelta(days=2)


def unit(component: ComponentType = ComponentType.RED_CELLS, **changes: object) -> ComponentUnit:
    values: dict[str, object] = {
        "unit_id": "U-1", "donation_id": "DON-1", "parent_unit_id": None,
        "component_type": component, "blood_group": BloodGroup.O_NEG,
        "status": ComponentStatus.AVAILABLE, "volume_ml": 280,
        "collected_at": COLLECTED, "expires_at": COLLECTED + timedelta(days=42),
        "created_at": COLLECTED}
    values.update(changes)
    return ComponentUnit(**values)  # type: ignore[arg-type]


def order(kind: md.ModificationType = md.ModificationType.IRRADIATION,
          component: ComponentType = ComponentType.RED_CELLS,
          **changes: object) -> md.ModificationOrder:
    base = unit(component)
    values: dict[str, object] = {
        "order_id": "MO-1", "unit_id": "U-1", "component_type": component,
        "modification_type": kind, "requested_by": "nurse-1",
        "requested_at": REQUESTED, "collected_at": base.collected_at,
        "original_expires_at": base.expires_at, "parent_volume_ml": 280,
        "dose_gy": 25}
    values.update(changes)
    return md.ModificationOrder(**values)  # type: ignore[arg-type]


def refused(code: str, call: object) -> None:
    with pytest.raises(VeinlineError) as caught:
        call()  # type: ignore[operator]
    assert caught.value.code == code


def test_allowed_matrix_is_exact() -> None:
    expected = {
        md.ModificationType.IRRADIATION: {"whole_blood", "red_cells", "platelets"},
        md.ModificationType.WASHING: {"red_cells", "platelets"},
        md.ModificationType.VOLUME_REDUCTION: {"red_cells", "platelets"},
        md.ModificationType.ALIQUOTING: {"red_cells"},
        md.ModificationType.LEUKODEPLETION_PRE_STORAGE:
            {"whole_blood", "red_cells", "platelets"},
        md.ModificationType.LEUKODEPLETION_POST_STORAGE:
            {"whole_blood", "red_cells", "platelets"},
        md.ModificationType.PATHOGEN_REDUCTION: set(),
    }
    for kind, names in expected.items():
        assert {item.value for item in ComponentType
                if md.allowed(kind, item)} == names
    assert md.ModificationType.LEUKODEPLETION_PRE_STORAGE.is_leukodepletion
    assert not md.ModificationType.WASHING.is_leukodepletion
    assert md.OrderStatus.REQUESTED.is_open
    assert not md.OrderStatus.COMPLETED.is_open


def test_pathogen_reduction_hands_off_and_denied_pairs_refuse() -> None:
    refused("modification_pathogen_reduction_handoff", lambda: md.validate_request(
        order(md.ModificationType.PATHOGEN_REDUCTION, dose_gy=0), unit()))
    refused("modification_not_allowed_for_component", lambda: md.validate_request(
        order(component=ComponentType.PLASMA), unit(ComponentType.PLASMA)))
    refused("modification_not_allowed_for_component", lambda: md.validate_request(
        order(md.ModificationType.ALIQUOTING, ComponentType.PLATELETS, dose_gy=0,
              aliquot_volumes_ml=(50, 50)), unit(ComponentType.PLATELETS)))
    refused("modification_pathogen_reduction_handoff", lambda: md.modified_expiry(
        order(md.ModificationType.PATHOGEN_REDUCTION, dose_gy=0), REQUESTED))


def test_snapshot_mismatches_and_dead_units_refuse() -> None:
    refused("modification_component_mismatch", lambda: md.validate_request(
        order(component=ComponentType.PLATELETS), unit()))
    refused("modification_volume_mismatch", lambda: md.validate_request(
        order(parent_volume_ml=279), unit()))
    refused("modification_expiry_mismatch", lambda: md.validate_request(
        order(original_expires_at=COLLECTED + timedelta(days=41)), unit()))
    refused("modification_collection_mismatch", lambda: md.validate_request(
        order(collected_at=COLLECTED + timedelta(hours=1)), unit()))
    refused("modification_unit_not_live", lambda: md.validate_request(
        order(), unit(status=ComponentStatus.ISSUED)))
    refused("already_irradiated", lambda: md.validate_request(
        order(), unit(irradiated_at=REQUESTED)))
    washing = order(md.ModificationType.WASHING, dose_gy=0, wash_cycles=2)
    refused("already_washed", lambda: md.validate_request(
        washing, unit(washed_at=REQUESTED)))
    assert md.validate_request(washing, unit()).wash_cycles == 2


@pytest.mark.parametrize(("changes", "code"), [
    ({"dose_gy": 24}, "modification_dose_out_of_range"),
    ({"dose_gy": 51}, "modification_dose_out_of_range"),
    ({"wash_cycles": 1}, "modification_parameter_not_applicable"),
    ({"filter_lot": "F-1"}, "modification_parameter_not_applicable"),
])
def test_irradiation_parameters_exact(changes: dict[str, object], code: str) -> None:
    refused(code, lambda: md.validate_request(order(**changes), unit()))
    assert md.validate_request(order(dose_gy=50), unit()).dose_gy == 50


def test_each_type_parameters_validated_exactly() -> None:
    cases = [
        (order(md.ModificationType.WASHING, dose_gy=0, wash_cycles=4),
         "modification_wash_cycles_out_of_range"),
        (order(md.ModificationType.VOLUME_REDUCTION, dose_gy=0,
               target_volume_ml=111), "modification_target_out_of_range"),
        (order(md.ModificationType.VOLUME_REDUCTION, dose_gy=0,
               target_volume_ml=253), "modification_target_out_of_range"),
        (order(md.ModificationType.ALIQUOTING, dose_gy=0,
               aliquot_volumes_ml=(60,)), "modification_aliquot_count_out_of_range"),
        (order(md.ModificationType.ALIQUOTING, dose_gy=0,
               aliquot_volumes_ml=(9, 60, 60, 60, 60)),
         "modification_aliquot_volume_out_of_range"),
        (order(md.ModificationType.ALIQUOTING, dose_gy=0,
               aliquot_volumes_ml=(60, 60, 60, 60, 60)),
         "modification_aliquots_exceed_parent"),
        (order(md.ModificationType.ALIQUOTING, dose_gy=0,
               aliquot_volumes_ml=(50, 50, 50, 50)),
         "modification_residual_too_large"),
        (order(md.ModificationType.LEUKODEPLETION_POST_STORAGE, dose_gy=0),
         "invalid_filter_lot"),
    ]
    for candidate, code in cases:
        refused(code, lambda candidate=candidate: md.validate_request(candidate, unit()))
    volume = order(md.ModificationType.VOLUME_REDUCTION, dose_gy=0,
                   target_volume_ml=112)
    assert md.validate_request(volume, unit()).target_volume_ml == 112
    leuko = order(md.ModificationType.LEUKODEPLETION_POST_STORAGE, dose_gy=0,
                  filter_lot="F-9")
    assert md.validate_request(leuko, unit()).filter_lot == "F-9"


def test_aliquot_arithmetic_is_exact() -> None:
    volumes = (50, 50, 50, 50, 60)
    assert md.aliquot_residual(280, volumes) == 20
    assert sum(volumes) + md.aliquot_residual(280, volumes) == 280
    candidate = order(md.ModificationType.ALIQUOTING, dose_gy=0,
                      aliquot_volumes_ml=volumes)
    assert md.validate_request(candidate, unit()).aliquot_volumes_ml == volumes


def test_windows_and_minimum_remaining_shelf_life() -> None:
    late = order(requested_at=COLLECTED + timedelta(days=15))
    refused("modification_irradiation_window_missed",
            lambda: md.validate_request(late, unit()))
    pre = order(md.ModificationType.LEUKODEPLETION_PRE_STORAGE, dose_gy=0,
                filter_lot="F-1", requested_at=COLLECTED + timedelta(hours=49))
    refused("modification_pre_storage_window_missed",
            lambda: md.validate_request(pre, unit()))
    early = replace(pre, requested_at=COLLECTED + timedelta(hours=48))
    assert md.validate_request(early, unit()).status is md.OrderStatus.REQUESTED
    short = order(requested_at=COLLECTED + timedelta(days=13),
                  original_expires_at=COLLECTED + timedelta(days=14))
    refused("modification_insufficient_shelf_life",
            lambda: md.validate_request(short, unit(
                expires_at=COLLECTED + timedelta(days=14))))


def test_modified_expiry_exact_per_type() -> None:
    done = COLLECTED + timedelta(days=10)
    assert md.modified_expiry(order(), done) == done + timedelta(days=28)
    near = order(original_expires_at=done + timedelta(days=3))
    assert md.modified_expiry(near, done) == done + timedelta(days=3)
    platelets = order(component=ComponentType.PLATELETS)
    assert md.modified_expiry(platelets, done) == platelets.original_expires_at
    washing = order(md.ModificationType.WASHING, dose_gy=0, wash_cycles=1)
    assert md.modified_expiry(washing, done) == done + timedelta(hours=24)
    assert md.modified_expiry(replace(washing, original_expires_at=done
                                      + timedelta(hours=2)), done) == \
        done + timedelta(hours=2)
    closed = order(md.ModificationType.ALIQUOTING, dose_gy=0,
                   aliquot_volumes_ml=(50, 50, 50, 50, 60))
    assert md.modified_expiry(closed, done) == closed.original_expires_at
    assert md.modified_expiry(replace(closed, open_system=True), done) == \
        done + timedelta(hours=24)
    volume = order(md.ModificationType.VOLUME_REDUCTION, dose_gy=0,
                   target_volume_ml=140, open_system=True)
    assert md.modified_expiry(volume, done) == done + timedelta(hours=24)
    assert md.modified_expiry(replace(volume, open_system=False), done) == \
        volume.original_expires_at
    pre = order(md.ModificationType.LEUKODEPLETION_PRE_STORAGE, dose_gy=0,
                filter_lot="F-1")
    assert md.modified_expiry(pre, done) == pre.original_expires_at
    post = order(md.ModificationType.LEUKODEPLETION_POST_STORAGE, dose_gy=0,
                 filter_lot="F-1")
    assert md.modified_expiry(post, done) == done + timedelta(hours=24)
