"""Blood groups, component types, and compatibility rules.

Compatibility is derived from antigen/antibody logic rather than a
hand-typed table, so the red-cell and plasma rules cannot drift apart:
red cells carry antigens the recipient must not react to, while plasma
carries antibodies that must not react with the recipient's antigens.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from veinline.errors import ValidationError


class AboGroup(Enum):
    # "O" is the established name of the group, not a variable abbreviation.
    O = "O"  # noqa: E741
    A = "A"
    B = "B"
    AB = "AB"

    @property
    def antigens(self) -> frozenset[str]:
        if self is AboGroup.O:
            return frozenset()
        if self is AboGroup.AB:
            return frozenset({"A", "B"})
        return frozenset({self.value})

    @property
    def antibodies(self) -> frozenset[str]:
        # Plasma antibodies target the A/B antigens the person lacks.
        return frozenset({"A", "B"}) - self.antigens


class BloodGroup(Enum):
    O_NEG = "O-"
    O_POS = "O+"
    A_NEG = "A-"
    A_POS = "A+"
    B_NEG = "B-"
    B_POS = "B+"
    AB_NEG = "AB-"
    AB_POS = "AB+"

    @property
    def abo(self) -> AboGroup:
        return AboGroup(self.value[:-1])

    @property
    def rh_positive(self) -> bool:
        return self.value.endswith("+")

    @classmethod
    def parse(cls, text: str) -> BloodGroup:
        normalised = text.strip().upper().replace(" ", "")
        for group in cls:
            if group.value == normalised:
                return group
        valid = ", ".join(group.value for group in cls)
        raise ValidationError(
            f"unknown blood group {text!r}; expected one of {valid}",
            code="unknown_blood_group",
        )


class ComponentType(Enum):
    WHOLE_BLOOD = "whole_blood"
    RED_CELLS = "red_cells"
    PLASMA = "plasma"
    PLATELETS = "platelets"
    CRYOPRECIPITATE = "cryoprecipitate"

    @classmethod
    def parse(cls, text: str) -> ComponentType:
        normalised = text.strip().lower().replace("-", "_").replace(" ", "_")
        for component in cls:
            if component.value == normalised:
                return component
        valid = ", ".join(component.value for component in cls)
        raise ValidationError(
            f"unknown component type {text!r}; expected one of {valid}",
            code="unknown_component_type",
        )


@dataclass(frozen=True)
class ComponentSpec:
    """Default handling limits for a component type.

    Shelf life and storage bands are service policy defaults; a service
    may tighten them in configuration but the code never widens them
    silently for an individual unit.
    """

    shelf_life_days: int
    storage_min_celsius: float
    storage_max_celsius: float
    typical_volume_ml: int


COMPONENT_SPECS: dict[ComponentType, ComponentSpec] = {
    ComponentType.WHOLE_BLOOD: ComponentSpec(35, 2.0, 6.0, 450),
    ComponentType.RED_CELLS: ComponentSpec(42, 2.0, 6.0, 280),
    ComponentType.PLASMA: ComponentSpec(365, -40.0, -25.0, 250),
    ComponentType.PLATELETS: ComponentSpec(7, 20.0, 24.0, 300),
    ComponentType.CRYOPRECIPITATE: ComponentSpec(365, -40.0, -25.0, 15),
}


def red_cell_compatible(donor: BloodGroup, recipient: BloodGroup) -> bool:
    """True when donor red cells carry no antigen the recipient reacts to."""
    if donor.rh_positive and not recipient.rh_positive:
        return False
    return donor.abo.antigens <= recipient.abo.antigens


def plasma_compatible(donor: BloodGroup, recipient: BloodGroup) -> bool:
    """True when donor plasma antibodies cannot attack recipient antigens.

    Rh type does not decide plasma compatibility, so it is ignored here
    deliberately rather than by omission.
    """
    return not (donor.abo.antibodies & recipient.abo.antigens)


def platelet_compatible(donor: BloodGroup, recipient: BloodGroup) -> bool:
    """Platelets follow the plasma rule for ABO, with an Rh caution.

    Rh-positive platelets given to an Rh-negative recipient can sensitise
    the recipient, so they are reported incompatible for routine issue;
    an emergency override is a clinical decision recorded elsewhere,
    never a silent default here.
    """
    if donor.rh_positive and not recipient.rh_positive:
        return False
    return plasma_compatible(donor, recipient)


def compatible(donor: BloodGroup, recipient: BloodGroup, component: ComponentType) -> bool:
    if component in (ComponentType.RED_CELLS, ComponentType.WHOLE_BLOOD):
        return red_cell_compatible(donor, recipient)
    if component is ComponentType.PLATELETS:
        return platelet_compatible(donor, recipient)
    return plasma_compatible(donor, recipient)


def compatible_donor_groups(
    recipient: BloodGroup, component: ComponentType
) -> tuple[BloodGroup, ...]:
    """Every donor group that may supply ``component`` to ``recipient``."""
    return tuple(group for group in BloodGroup if compatible(group, recipient, component))


def is_universal_donor(group: BloodGroup, component: ComponentType) -> bool:
    return all(compatible(group, recipient, component) for recipient in BloodGroup)
