import pytest

from veinline.blood import (
    COMPONENT_SPECS,
    BloodGroup,
    ComponentType,
    compatible,
    compatible_donor_groups,
    is_universal_donor,
    plasma_compatible,
    red_cell_compatible,
)
from veinline.errors import ValidationError


def test_parse_normalises_case_and_space() -> None:
    assert BloodGroup.parse(" ab+ ") is BloodGroup.AB_POS
    assert BloodGroup.parse("o-") is BloodGroup.O_NEG


def test_parse_rejects_unknown_group() -> None:
    with pytest.raises(ValidationError) as caught:
        BloodGroup.parse("C+")
    assert caught.value.code == "unknown_blood_group"
    assert caught.value.exit_status == 2


def test_o_negative_is_universal_red_cell_donor() -> None:
    assert is_universal_donor(BloodGroup.O_NEG, ComponentType.RED_CELLS)
    assert not is_universal_donor(BloodGroup.O_POS, ComponentType.RED_CELLS)


def test_ab_is_universal_plasma_donor() -> None:
    assert is_universal_donor(BloodGroup.AB_POS, ComponentType.PLASMA)
    assert is_universal_donor(BloodGroup.AB_NEG, ComponentType.PLASMA)
    assert not is_universal_donor(BloodGroup.O_NEG, ComponentType.PLASMA)


def test_rh_positive_red_cells_never_go_to_rh_negative() -> None:
    for donor in BloodGroup:
        for recipient in BloodGroup:
            if donor.rh_positive and not recipient.rh_positive:
                assert not red_cell_compatible(donor, recipient)


def test_plasma_rule_is_the_inverse_of_red_cells_for_abo() -> None:
    assert plasma_compatible(BloodGroup.AB_NEG, BloodGroup.O_POS)
    assert not plasma_compatible(BloodGroup.O_NEG, BloodGroup.AB_POS)
    assert plasma_compatible(BloodGroup.A_POS, BloodGroup.O_NEG)
    assert not plasma_compatible(BloodGroup.A_POS, BloodGroup.B_NEG)


def test_ab_positive_recipient_accepts_every_red_cell_group() -> None:
    groups = compatible_donor_groups(BloodGroup.AB_POS, ComponentType.RED_CELLS)
    assert set(groups) == set(BloodGroup)


def test_o_negative_recipient_accepts_only_o_negative_red_cells() -> None:
    groups = compatible_donor_groups(BloodGroup.O_NEG, ComponentType.RED_CELLS)
    assert groups == (BloodGroup.O_NEG,)


def test_platelets_apply_rh_caution() -> None:
    assert compatible(BloodGroup.AB_NEG, BloodGroup.O_NEG, ComponentType.PLATELETS)
    assert not compatible(BloodGroup.AB_POS, BloodGroup.O_NEG, ComponentType.PLATELETS)


def test_every_component_has_a_spec() -> None:
    assert set(COMPONENT_SPECS) == set(ComponentType)
    for spec in COMPONENT_SPECS.values():
        assert spec.shelf_life_days > 0
        assert spec.storage_min_celsius < spec.storage_max_celsius
        assert spec.typical_volume_ml > 0


def test_component_parse_rejects_unknown() -> None:
    assert ComponentType.parse("Red Cells") is ComponentType.RED_CELLS
    with pytest.raises(ValidationError):
        ComponentType.parse("serum")
