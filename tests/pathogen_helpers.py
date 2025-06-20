"""Factories for pathogen-reduction tests.

The default unit is a 300 ml platelet unit collected four days
before treatment, so amotosalen (255..325 ml) applies. Plasma and
whole-blood variants keep volumes inside their own protocol bands.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

from veinline import pathogen
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit, initial_expiry

COLLECTED_AT = datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc)
TREATED_AT = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
CHECKED_AT = datetime(2026, 12, 24, 11, 0, tzinfo=timezone.utc)

_VOLUMES = {ComponentType.PLATELETS: 300, ComponentType.PLASMA: 280,
            ComponentType.WHOLE_BLOOD: 450, ComponentType.RED_CELLS: 280,
            ComponentType.CRYOPRECIPITATE: 15}


def make_unit(unit_id: str = "DON-1-PLT1",
              component_type: ComponentType = ComponentType.PLATELETS,
              **overrides: object) -> ComponentUnit:
    unit = ComponentUnit(unit_id, "DON-1", None, component_type, BloodGroup.O_NEG,
                         ComponentStatus.QUARANTINED, _VOLUMES[component_type], COLLECTED_AT,
                         initial_expiry(component_type, COLLECTED_AT), COLLECTED_AT)
    return replace(unit, **overrides)  # type: ignore[arg-type]


def plasma_unit(unit_id: str = "DON-1-PLS1", **overrides: object) -> ComponentUnit:
    return make_unit(unit_id, ComponentType.PLASMA, **overrides)


def make_treatment(unit: ComponentUnit | None = None,
                   method: pathogen.PrtMethod = pathogen.PrtMethod.AMOTOSALEN_UVA,
                   **overrides: object) -> pathogen.PathogenTreatment:
    treated_unit = unit or make_unit()
    protocol = pathogen.protocol_for(method, treated_unit.component_type)
    illumination = Fraction(4) if protocol is None else (
        protocol.illumination_min_minutes + protocol.illumination_max_minutes) / 2
    treatment = pathogen.build_treatment(
        "PRT-1", treated_unit, method, volume_ml=treated_unit.volume_ml,
        illumination_minutes=illumination, treated_at=TREATED_AT, treated_by="tech-1")
    return replace(treatment, **overrides)  # type: ignore[arg-type]


def make_check(treatment_id: str = "PRT-1", **overrides: object) -> pathogen.QualityCheck:
    check = pathogen.QualityCheck("QC-1", treatment_id, CHECKED_AT, "tech-2",
                                  Fraction(320), Fraction(288), None)
    return replace(check, **overrides)  # type: ignore[arg-type]
