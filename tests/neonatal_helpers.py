"""Seed a neonatal patient and suitable/unsuitable parent units."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from conftest import ACTOR, NOW, seed_donation, seed_unit
from veinline.blood import BloodGroup, ComponentType
from veinline.neonatal import NeonatalPatient, NeonatalRequirements
from veinline.neonatal_store import NeonatalStore
from veinline.store import Store
from veinline.timeutil import format_datetime

STRICT = NeonatalRequirements(irradiated=True, cmv_negative=True, max_age_days=7)
RC = ComponentType.RED_CELLS
STRICT_K = NeonatalRequirements(irradiated=True, cmv_negative=True,
                                max_age_days=7, required_antigens=("K",))
BABY = NeonatalPatient("BABY-1", BloodGroup.O_NEG, date(2026, 12, 20), 2500, NOW, "nurse-1")


@pytest.fixture()
def baby_store(store: Store) -> Store:
    add_baby(store)
    return store


def add_baby(store: Store, ref: str = "BABY-1", *, group: BloodGroup = BloodGroup.O_NEG,
             weight_grams: int = 2500, born: date = date(2026, 12, 20)) -> NeonatalPatient:
    patient = NeonatalPatient(ref, group, born, weight_grams, NOW, ACTOR)
    return NeonatalStore(store).register_patient(patient, actor=ACTOR)


def add_parent(store: Store, unit_id: str = "U-1", *, donor_id: str = "D-1",
               volume_ml: int = 170, group: str = "O-", status: str = "available",
               collected_days_ago: int = 3, irradiated: bool = True,
               cmv_negative: bool | None = True,
               component_type: str = "red_cells") -> str:
    donation_id = f"DON-{unit_id}"
    seed_donation(store, donation_id, donor_id=donor_id, blood_group=group,
                  collected_at=NOW - timedelta(days=collected_days_ago))
    seed_unit(store, unit_id, donation_id, component_type=component_type, blood_group=group,
              status=status, volume_ml=volume_ml,
              collected_at=NOW - timedelta(days=collected_days_ago),
              expires_at=NOW + timedelta(days=30))
    if irradiated:
        store.execute("UPDATE component_units SET irradiated_at = ? WHERE unit_id = ?",
                      (format_datetime(NOW - timedelta(days=1)), unit_id))
    if cmv_negative is not None:
        NeonatalStore(store).record_cmv(unit_id, cmv_negative=cmv_negative, actor=ACTOR, at=NOW)
    return unit_id

