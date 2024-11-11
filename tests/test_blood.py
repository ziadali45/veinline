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

BG = BloodGroup
CT = ComponentType


def test_parse_normalises_case_and_space() -> None:
    assert BG.parse(" ab+ ") is BG.AB_POS
    assert BG.parse("o-") is BG.O_NEG


def test_parse_rejects_unknown_group() -> None:
    with pytest.raises(ValidationError) as caught:
        BG.parse("C+")
    assert (caught.value.code, caught.value.exit_status) == ("unknown_blood_group", 2)


def test_o_negative_is_universal_red_cell_donor() -> None:
    assert is_universal_donor(BG.O_NEG, CT.RED_CELLS)
    assert not is_universal_donor(BG.O_POS, CT.RED_CELLS)


def test_ab_is_universal_plasma_donor() -> None:
    assert is_universal_donor(BG.AB_POS, CT.PLASMA)
    assert is_universal_donor(BG.AB_NEG, CT.PLASMA)
    assert not is_universal_donor(BG.O_NEG, CT.PLASMA)


def test_rh_positive_red_cells_never_go_to_rh_negative() -> None:
    for donor in BG:
        for recipient in BG:
            if donor.rh_positive and not recipient.rh_positive:
                assert not red_cell_compatible(donor, recipient)


def test_plasma_rule_is_the_inverse_of_red_cells_for_abo() -> None:
    assert plasma_compatible(BG.AB_NEG, BG.O_POS)
    assert not plasma_compatible(BG.O_NEG, BG.AB_POS)
    assert plasma_compatible(BG.A_POS, BG.O_NEG)
    assert not plasma_compatible(BG.A_POS, BG.B_NEG)


def test_ab_positive_recipient_accepts_every_red_cell_group() -> None:
    assert set(compatible_donor_groups(BG.AB_POS, CT.RED_CELLS)) == set(BG)


def test_o_negative_recipient_accepts_only_o_negative_red_cells() -> None:
    assert compatible_donor_groups(BG.O_NEG, CT.RED_CELLS) == (BG.O_NEG,)


def test_platelets_apply_rh_caution() -> None:
    assert compatible(BG.AB_NEG, BG.O_NEG, CT.PLATELETS)
    assert not compatible(BG.AB_POS, BG.O_NEG, CT.PLATELETS)


def test_every_component_has_a_spec() -> None:
    assert set(COMPONENT_SPECS) == set(CT)
    for spec in COMPONENT_SPECS.values():
        assert spec.shelf_life_days > 0
        assert spec.storage_min_celsius < spec.storage_max_celsius
        assert spec.typical_volume_ml > 0


def test_component_parse_rejects_unknown() -> None:
    assert CT.parse("Red Cells") is CT.RED_CELLS
    with pytest.raises(ValidationError):
        CT.parse("serum")
