"""Factories for component tests, seeded through real creators."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from conftest import raises_code
from veinline.blood import BloodGroup, ComponentType
from veinline.components import ComponentStatus, ComponentUnit, Units, initial_expiry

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
