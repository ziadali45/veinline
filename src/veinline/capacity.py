"""Donor centre capacity planning: stations, staff, demand, scenarios.

A plan describes one centre over a period: how many sessions run, how
long each session opens, the chairs and beds available, how long a
donor occupies each (plus turnaround between donors), and the nurses,
screeners, and medical officers rostered with the minutes each spends
per donor. Throughput is exact integer arithmetic per session --
minutes left over at the end of a session cannot be carried into the
next, so every capacity floors per session before scaling by the
session count. Chairs and beds work in parallel, so station capacity
is their sum; staff capacities are ceilings over that sum, and the
smallest of the four is the effective capacity and the bottleneck.
Demand coverage, shortfall, staff ratios, and expected usable yield
are exact ``Fraction`` values, never rounded floats. A scenario adds
sessions, minutes, stations, or staff to a plan and is judged by the
same arithmetic, so its yield gain is reproducible by hand.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import (
    cleaned_record,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_text,
)

MAX_PERIOD_DAYS = 366
MAX_SESSIONS = 1464  # four sessions a day for a leap year
MAX_SESSION_MINUTES = 960
MAX_STATIONS = 200
MAX_STAFF = 200
MAX_DEMAND = 10_000_000
MAX_EXTENDED_MINUTES = 480


@dataclass(frozen=True)
class CapacityInputs:
    """The numbers one plan (or scenario variant) is judged from."""

    period_days: int
    sessions: int
    session_minutes: int
    chairs: int
    beds: int
    chair_minutes: int  # donor occupancy of one chair
    bed_minutes: int  # donor occupancy of one bed
    turnaround_minutes: int  # cleaning/reset between donors, both kinds
    nurses: int
    screeners: int
    medical_officers: int
    nurse_minutes: int  # nurse time per donor
    screener_minutes: int
    medical_officer_minutes: int
    demand_donations: int
    yield_fraction: Fraction  # usable share of collected donations

    @property
    def stations(self) -> int:
        return self.chairs + self.beds


# (field, minimum, maximum) for every bounded integer input; the
# station pair additionally needs at least one station between them.
_INPUT_BOUNDS = (
    ("period_days", 1, MAX_PERIOD_DAYS), ("sessions", 1, MAX_SESSIONS),
    ("session_minutes", 30, MAX_SESSION_MINUTES),
    ("chairs", 0, MAX_STATIONS), ("beds", 0, MAX_STATIONS),
    ("chair_minutes", 5, 240), ("bed_minutes", 5, 480),
    ("turnaround_minutes", 0, 120),
    ("nurses", 1, MAX_STAFF), ("screeners", 1, MAX_STAFF),
    ("medical_officers", 1, MAX_STAFF),
    ("nurse_minutes", 1, 120), ("screener_minutes", 1, 60),
    ("medical_officer_minutes", 1, 60), ("demand_donations", 0, MAX_DEMAND),
)


def validate_inputs(inputs: CapacityInputs) -> CapacityInputs:
    """Refuse inputs that cannot describe a runnable centre."""
    for field, low, high in _INPUT_BOUNDS:
        require_int_range(getattr(inputs, field), field, minimum=low, maximum=high)
    if inputs.stations < 1:
        reject("a centre needs at least one chair or bed", "no_stations")
    require_exact_in_band(inputs.yield_fraction, "yield_fraction",
                          (Fraction(1, 1000), Fraction(1)))
    return inputs


@dataclass(frozen=True, kw_only=True)
class CapacityPlan(Noted):
    """One recorded centre plan; inputs flatten into its table row."""

    plan_id: str
    centre_name: str
    inputs: CapacityInputs
    recorded_at: datetime
    actor: str


def validate_plan(plan: CapacityPlan) -> CapacityPlan:
    return cleaned_record(plan, plan_id=require_identifier,
                          centre_name=require_text, actor=require_text,
                          inputs=validate_inputs(plan.inputs))


@dataclass(frozen=True, kw_only=True)
class ScenarioRecord(Noted):
    """One recorded what-if against a plan; deltas only, never edits."""

    scenario_id: str
    plan_id: str
    extra_sessions: int = 0
    extended_minutes: int = 0  # added to every session's opening
    extra_chairs: int = 0
    extra_beds: int = 0
    extra_nurses: int = 0
    extra_screeners: int = 0
    extra_medical_officers: int = 0
    recorded_at: datetime
    actor: str


_DELTA_BOUNDS = (
    ("extra_sessions", MAX_PERIOD_DAYS), ("extended_minutes", MAX_EXTENDED_MINUTES),
    ("extra_chairs", MAX_STATIONS), ("extra_beds", MAX_STATIONS),
    ("extra_nurses", MAX_STAFF), ("extra_screeners", MAX_STAFF),
    ("extra_medical_officers", MAX_STAFF),
)


def validate_scenario(scenario: ScenarioRecord) -> ScenarioRecord:
    """Bound every delta; a scenario that changes nothing is refused."""
    for field, high in _DELTA_BOUNDS:
        require_int_range(getattr(scenario, field), field, minimum=0, maximum=high)
    if not any(getattr(scenario, field) for field, _ in _DELTA_BOUNDS):
        reject("a scenario must add sessions, minutes, stations, or staff",
               "empty_scenario")
    return cleaned_record(scenario, scenario_id=require_identifier,
                          plan_id=require_identifier, actor=require_text)


def scenario_inputs(plan: CapacityPlan, scenario: ScenarioRecord) -> CapacityInputs:
    """The plan's inputs with the scenario deltas applied, revalidated.

    Revalidation is what refuses, say, extending a 960-minute session:
    the variant must itself describe a runnable centre.
    """
    base = plan.inputs
    return validate_inputs(replace(
        base, sessions=base.sessions + scenario.extra_sessions,
        session_minutes=base.session_minutes + scenario.extended_minutes,
        chairs=base.chairs + scenario.extra_chairs,
        beds=base.beds + scenario.extra_beds,
        nurses=base.nurses + scenario.extra_nurses,
        screeners=base.screeners + scenario.extra_screeners,
        medical_officers=base.medical_officers + scenario.extra_medical_officers))

