"""Seeded plasma units with cleared viral markers for fractionation tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import seed_donation, seed_unit
from veinline import fractionation as frac
from veinline.store import Store
from veinline.timeutil import format_datetime

COLLECTED = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
ASSEMBLED = COLLECTED + timedelta(days=10)
HOLD_ENDS = COLLECTED + timedelta(days=60)


def seed_markers(store: Store, donation_id: str, *, skip: str = "",
                 reactive: str = "") -> None:
    for code in frac.VIRAL_MARKERS:
        if code.value == skip:
            continue
        result = "reactive" if code.value == reactive else "negative"
        store.execute(
            "INSERT INTO test_results (result_id, donation_id, test_code, stage,"
            " result, performed_at, performed_by) VALUES (?, ?, ?, 'initial', ?, ?, ?)",
            (f"TR-{donation_id}-{code.value}", donation_id, code.value, result,
             format_datetime(COLLECTED + timedelta(hours=3)), "tech-1"))


def seed_plasma(store: Store, n: int = 1, *, volume_ml: int = 220,
                collected_at: datetime = COLLECTED,
                donation_type: str = "whole_blood", markers: bool = True,
                frozen_hours: float | None = 6, status: str = "quarantined",
                skip_marker: str = "", reactive_marker: str = "") -> str:
    donation_id, unit_id = f"DON-{n}", f"PLS-{n}"
    seed_donation(store, donation_id, donor_id=f"D-{n}", donation_type=donation_type,
                  collected_at=collected_at, volume_ml=650)
    seed_unit(store, unit_id, donation_id, component_type="plasma",
              status=status, volume_ml=volume_ml, collected_at=collected_at,
              expires_at=collected_at + timedelta(days=365))
    if frozen_hours is not None:
        frozen = collected_at + timedelta(hours=frozen_hours)
        store.execute("UPDATE component_units SET frozen_at = ? WHERE unit_id = ?",
                      (format_datetime(frozen), unit_id))
    if markers:
        seed_markers(store, donation_id, skip=skip_marker, reactive=reactive_marker)
    return unit_id
