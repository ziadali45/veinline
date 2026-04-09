"""Shared capacity fixtures: one centre whose arithmetic is hand-checked.

20 sessions of 360 minutes, 10 chairs (35+10 turnaround = 45 cycle,
8 slots) and 4 beds (80+10 = 90 cycle, 4 slots) give 1600 + 320 =
1920 station places; nurses 3840, screeners 2160, medical officers
2880, so stations bind against demand 2000: gap 80, coverage 24/25.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

from veinline.capacity import CapacityInputs, CapacityPlan, ScenarioRecord

AT = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)


def make_inputs(**changes: object) -> CapacityInputs:
    inputs = CapacityInputs(
        period_days=28, sessions=20, session_minutes=360, chairs=10, beds=4,
        chair_minutes=35, bed_minutes=80, turnaround_minutes=10, nurses=8,
        screeners=3, medical_officers=2, nurse_minutes=15, screener_minutes=10,
        medical_officer_minutes=5, demand_donations=2000,
        yield_fraction=Fraction(9, 10))
    return replace(inputs, **changes)  # type: ignore[arg-type]


def make_plan(plan_id: str = "CAP-1", *, centre_name: str = "Central Donor Centre",
              actor: str = "ops-1", notes: str = "", **changes: object) -> CapacityPlan:
    return CapacityPlan(plan_id=plan_id, centre_name=centre_name,
                        inputs=make_inputs(**changes), recorded_at=AT, actor=actor,
                        notes=notes)


def make_scenario(scenario_id: str = "SCN-1", plan_id: str = "CAP-1",
                  **changes: object) -> ScenarioRecord:
    return ScenarioRecord(scenario_id=scenario_id, plan_id=plan_id,
                          recorded_at=AT, actor="ops-1", **changes)  # type: ignore[arg-type]
