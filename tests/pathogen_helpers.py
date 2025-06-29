"""Factories for pathogen-reduction tests.

The default unit is a 300 ml platelet unit collected four days
before treatment, so amotosalen (255..325 ml) applies. Plasma and
whole-blood variants keep volumes inside their own protocol bands.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from conftest import seed_donation, seed_unit
from veinline import pathogen
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit, initial_expiry
from veinline.store import Store

COLLECTED_AT = datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc)
TREATED_AT = datetime(2026, 12, 24, 9, 30, tzinfo=timezone.utc)
CHECKED_AT = datetime(2026, 12, 24, 11, 0, tzinfo=timezone.utc)
AMOTOSALEN = pathogen.PrtMethod.AMOTOSALEN_UVA
RIBOFLAVIN = pathogen.PrtMethod.RIBOFLAVIN_UV
METHYLENE_BLUE = pathogen.PrtMethod.METHYLENE_BLUE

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
    illumination = overrides.pop("illumination_minutes", illumination)  # type: ignore[assignment]
    treated_at = overrides.pop("treated_at", TREATED_AT)
    treatment = pathogen.build_treatment(
        "PRT-1", treated_unit, method, volume_ml=treated_unit.volume_ml,
        illumination_minutes=illumination, treated_at=treated_at,  # type: ignore[arg-type]
        treated_by="tech-1")
    return replace(treatment, **overrides)  # type: ignore[arg-type]


def make_check(treatment_id: str = "PRT-1", **overrides: object) -> pathogen.QualityCheck:
    check = pathogen.QualityCheck("QC-1", treatment_id, CHECKED_AT, "tech-2",
                                  Fraction(320), Fraction(288), None)
    return replace(check, **overrides)  # type: ignore[arg-type]


def _seed_donation_once(store: Store) -> None:
    if not store.exists("SELECT 1 FROM donations WHERE donation_id = 'DON-1'"):
        seed_donation(store)


def seed_platelets(store: Store, unit_id: str = "DON-1-PLT1", volume_ml: int = 300) -> str:
    _seed_donation_once(store)
    seed_unit(store, unit_id, "DON-1", component_type="platelets", volume_ml=volume_ml,
              collected_at=COLLECTED_AT, expires_at=COLLECTED_AT + timedelta(days=7))
    return unit_id


def seed_plasma(store: Store, unit_id: str = "DON-1-PLS1", volume_ml: int = 280) -> str:
    _seed_donation_once(store)
    seed_unit(store, unit_id, "DON-1", component_type="plasma", volume_ml=volume_ml,
              collected_at=COLLECTED_AT, expires_at=COLLECTED_AT + timedelta(days=365))
    return unit_id
