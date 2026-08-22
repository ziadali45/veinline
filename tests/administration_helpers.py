"""Shared administration factories for domain and store tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import build
from veinline import administration as adm
from veinline import administration_monitoring as mon
from veinline.blood import ComponentType

T0 = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def episode(episode_id: str = "EP-1", **changes: object) -> adm.Episode:
    return build(adm.Episode, {
        "episode_id": episode_id, "patient_ref": "PAT-9", "unit_id": "U-100",
        "component_type": ComponentType.RED_CELLS, "indication": "anaemia",
        "prescribed_volume_ml": 280, "prescribed_rate_ml_hr": 400,
        "consent_confirmed": True, "planned_at": T0}, changes)


def check(check_id: str = "CHK-1", minutes: int = 10, **changes: object) -> adm.BedsideCheck:
    return build(adm.BedsideCheck, {
        "check_id": check_id, "episode_id": "EP-1", "checker_one": "nurse-1",
        "checker_two": "nurse-2", "unit_match": True, "patient_match": True,
        "checked_at": at(minutes)}, changes)


def vitals(phase: mon.VitalsPhase = mon.VitalsPhase.BASELINE, minutes: int = 5,
           observation_id: str | None = None, **changes: object) -> mon.VitalsObservation:
    return build(mon.VitalsObservation, {
        "observation_id": observation_id or f"OBS-{minutes}", "episode_id": "EP-1",
        "phase": phase, "observed_at": at(minutes), "temperature_tenths_c": 365,
        "pulse_bpm": 72, "systolic_mmhg": 120, "diastolic_mmhg": 80}, changes)
