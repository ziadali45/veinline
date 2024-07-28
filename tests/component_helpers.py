"""Factories for component tests, seeded through real creators."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from conftest import ACTOR, TODAY, make_donor, raises_code, seed_donation_row
from veinline.blood import BloodGroup, ComponentType
from veinline.component_store import ComponentStore
from veinline.components import ComponentStatus, ComponentUnit, Units, initial_expiry
from veinline.preparation import ComponentYield, Yields
from veinline.store import Store

COLLECTED = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
PREPARED = COLLECTED + timedelta(hours=4)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


def refused(code: str, call: Callable[[], object]) -> None:
    """Assert ``call`` raises exactly the stable error ``code``."""
    with raises_code(code):
        call()


def make_unit(
    unit_id: str = "U-1",
    *,
    component_type: ComponentType = ComponentType.RED_CELLS,
    group: BloodGroup = BloodGroup.O_NEG,
    status: ComponentStatus = ComponentStatus.QUARANTINED,
    volume_ml: int = 280,
    collected_at: datetime = COLLECTED,
    donation_id: str | None = "DON-1",
    **overrides: object,
) -> ComponentUnit:
    fields: dict[str, object] = {
        "unit_id": unit_id,
        "donation_id": donation_id,
        "parent_unit_id": None,
        "component_type": component_type,
        "blood_group": group,
        "status": status,
        "volume_ml": volume_ml,
        "collected_at": collected_at,
        "expires_at": initial_expiry(component_type, collected_at),
        "created_at": collected_at + timedelta(hours=4),
    }
    fields.update(overrides)
    return ComponentUnit(**fields)  # type: ignore[arg-type]


def platelet_units(
    count: int = 4, *, group: BloodGroup = BloodGroup.A_POS, volume_ml: int = 60
) -> Units:
    return tuple(
        make_unit(
            f"PLT-{index}",
            component_type=ComponentType.PLATELETS,
            group=group,
            volume_ml=volume_ml,
            donation_id=f"DON-{index}",
            collected_at=COLLECTED + timedelta(hours=index),
        )
        for index in range(1, count + 1)
    )


def seed_donation_via_sql(
    store: Store,
    donation_id: str = "DON-1",
    *,
    donor_id: str = "D-1",
    donation_type: str = "whole_blood",
    status: str = "collected",
    group: BloodGroup = BloodGroup.O_NEG,
    collected_at: datetime = COLLECTED,
    volume_ml: int = 450,
) -> str:
    """Seed a prerequisite donation row; collection itself is tested
    through the real creators in the donations area tests."""
    if not store.exists("SELECT 1 FROM donors WHERE donor_id = ?", (donor_id,)):
        store.add_donor(make_donor(donor_id, group), actor=ACTOR, today=TODAY)
    seed_donation_row(
        store,
        donation_id,
        donor_id=donor_id,
        status=status,
        donation_type=donation_type,
        blood_group=group.value,
        collected_at=collected_at,
        volume_ml=volume_ml,
    )
    return donation_id


def set_donation_status_via_sql(store: Store, donation_id: str, status: str) -> None:
    store.execute("UPDATE donations SET status = ? WHERE donation_id = ?", (status, donation_id))


def whole_blood_yields(
    red_ml: int = 280, plasma_ml: int = 250, platelet_ml: int | None = None
) -> Yields:
    yields = [
        ComponentYield(ComponentType.RED_CELLS, red_ml),
        ComponentYield(ComponentType.PLASMA, plasma_ml),
    ]
    if platelet_ml is not None:
        yields.append(ComponentYield(ComponentType.PLATELETS, platelet_ml))
    return tuple(yields)


def derive_whole_blood(
    store: Store,
    donation_id: str = "DON-1",
    *,
    group: BloodGroup = BloodGroup.O_NEG,
    platelet_ml: int | None = None,
    status: str = "collected",
    collected_at: datetime = COLLECTED,
    donor_id: str = "D-1",
) -> Units:
    seed_donation_via_sql(
        store, donation_id, donor_id=donor_id, group=group, status=status, collected_at=collected_at
    )
    if platelet_ml is None:
        yields = whole_blood_yields()
    else:
        # Buffy-coat platelets come out of the plasma fraction.
        yields = whole_blood_yields(plasma_ml=190, platelet_ml=platelet_ml)
    return ComponentStore(store).derive_components(
        donation_id, yields, actor=ACTOR, at=collected_at + timedelta(hours=4)
    )


def seed_platelet_parents(store: Store, count: int = 4) -> tuple[str, ...]:
    """Buffy-coat platelet units from distinct A+ donations, for pooling."""
    ids: list[str] = []
    for index in range(1, count + 1):
        units = derive_whole_blood(
            store,
            f"DON-{index}",
            group=BloodGroup.A_POS,
            platelet_ml=60,
            donor_id=f"D-{index}",
            collected_at=COLLECTED + timedelta(hours=index),
        )
        ids.append(units[-1].unit_id)
    return tuple(ids)


def audit_actions(store: Store, entity_id: str) -> list[str]:
    return [row["action"] for row in store.audit_trail("component_unit", entity_id)]
