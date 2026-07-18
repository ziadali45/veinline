"""Donor centre capacity assessment.

Plan and scenario records live in veinline.capacity_records and are
re-exported here. Throughput floors per session before scaling."""

from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction

from veinline.capacity_records import (
    MAX_DEMAND,
    MAX_EXTENDED_MINUTES,
    MAX_PERIOD_DAYS,
    MAX_SESSION_MINUTES,
    MAX_SESSIONS,
    MAX_STAFF,
    MAX_STATIONS,
    CapacityInputs,
    CapacityPlan,
    ScenarioRecord,
    scenario_inputs,
    validate_inputs,
    validate_plan,
    validate_scenario,
)
from veinline.failures import reject
from veinline.validation import (
    exact_rate,
)

__all__ = [
    "MAX_DEMAND",
    "MAX_EXTENDED_MINUTES",
    "MAX_PERIOD_DAYS",
    "MAX_SESSIONS",
    "MAX_SESSION_MINUTES",
    "MAX_STAFF",
    "MAX_STATIONS",
    "CapacityAssessment",
    "CapacityInputs",
    "CapacityPlan",
    "ScenarioAssessment",
    "ScenarioRecord",
    "assess",
    "assess_scenario",
    "extended_minutes_needed",
    "extra_sessions_needed",
    "scenario_inputs",
    "validate_inputs",
    "validate_plan",
    "validate_scenario",
]

@dataclass(frozen=True)
class CapacityAssessment:
    """Exact throughput, gap, ratios, and bottleneck for one input set."""

    inputs: CapacityInputs
    chair_cycle_minutes: int
    bed_cycle_minutes: int
    chair_slots_per_session: int  # donors per chair per session
    bed_slots_per_session: int
    chair_capacity: int
    bed_capacity: int
    station_capacity: int
    nurse_capacity: int
    screener_capacity: int
    medical_officer_capacity: int
    effective_capacity: int
    per_session_capacity: int
    bottleneck: str
    demand_gap: int  # demand - effective; positive is a shortfall
    coverage: Fraction | None  # effective / demand
    shortfall_fraction: Fraction | None  # max(gap, 0) / demand
    expected_usable: Fraction  # effective * yield_fraction
    stations_per_nurse: Fraction
    nurses_per_station: Fraction
    screeners_per_station: Fraction
    medical_officers_per_station: Fraction
    chairs_per_nurse: Fraction
    beds_per_nurse: Fraction
    chair_share: Fraction | None  # chair capacity / station capacity
    required_nurses: int  # staff to serve full station capacity
    required_screeners: int
    required_medical_officers: int
    idle_chair_minutes: int  # session-tail minutes no cycle fits in
    idle_bed_minutes: int

    @property
    def shortfall(self) -> bool:
        return self.demand_gap > 0

    @property
    def nurse_shortfall(self) -> int:
        return max(0, self.required_nurses - self.inputs.nurses)

    @property
    def screener_shortfall(self) -> int:
        return max(0, self.required_screeners - self.inputs.screeners)

    @property
    def medical_officer_shortfall(self) -> int:
        return max(0, self.required_medical_officers - self.inputs.medical_officers)


def _ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def assess(inputs: CapacityInputs) -> CapacityAssessment:
    """Judge one input set; capacities floor per session, then scale."""
    validate_inputs(inputs)
    chair_cycle = inputs.chair_minutes + inputs.turnaround_minutes
    bed_cycle = inputs.bed_minutes + inputs.turnaround_minutes
    chair_slots = inputs.session_minutes // chair_cycle
    bed_slots = inputs.session_minutes // bed_cycle
    chair_capacity = inputs.chairs * chair_slots * inputs.sessions
    bed_capacity = inputs.beds * bed_slots * inputs.sessions
    station_capacity = chair_capacity + bed_capacity
    staff = (
        ("nurses", inputs.nurses * inputs.session_minutes // inputs.nurse_minutes),
        ("screeners",
         inputs.screeners * inputs.session_minutes // inputs.screener_minutes),
        ("medical_officers",
         inputs.medical_officers * inputs.session_minutes
         // inputs.medical_officer_minutes),
    )
    # Staff ceilings are named before stations so a tie reports the
    # resource adding chairs cannot fix.
    ceilings = (*[(name, per_session * inputs.sessions) for name, per_session in staff],
                ("stations", station_capacity))
    bottleneck, effective = min(ceilings, key=lambda item: item[1])
    gap = inputs.demand_donations - effective
    staff_minutes = inputs.sessions * inputs.session_minutes

    def required(per_donor_minutes: int) -> int:
        return _ceil_div(station_capacity * per_donor_minutes, staff_minutes)

    return CapacityAssessment(
        inputs=inputs, chair_cycle_minutes=chair_cycle, bed_cycle_minutes=bed_cycle,
        chair_slots_per_session=chair_slots, bed_slots_per_session=bed_slots,
        chair_capacity=chair_capacity, bed_capacity=bed_capacity,
        station_capacity=station_capacity,
        nurse_capacity=ceilings[0][1], screener_capacity=ceilings[1][1],
        medical_officer_capacity=ceilings[2][1], effective_capacity=effective,
        per_session_capacity=effective // inputs.sessions, bottleneck=bottleneck,
        demand_gap=gap, coverage=exact_rate(effective, inputs.demand_donations),
        shortfall_fraction=exact_rate(max(gap, 0), inputs.demand_donations),
        expected_usable=effective * inputs.yield_fraction,
        stations_per_nurse=Fraction(inputs.stations, inputs.nurses),
        nurses_per_station=Fraction(inputs.nurses, inputs.stations),
        screeners_per_station=Fraction(inputs.screeners, inputs.stations),
        medical_officers_per_station=Fraction(inputs.medical_officers, inputs.stations),
        chairs_per_nurse=Fraction(inputs.chairs, inputs.nurses),
        beds_per_nurse=Fraction(inputs.beds, inputs.nurses),
        chair_share=exact_rate(chair_capacity, station_capacity),
        required_nurses=required(inputs.nurse_minutes),
        required_screeners=required(inputs.screener_minutes),
        required_medical_officers=required(inputs.medical_officer_minutes),
        idle_chair_minutes=(inputs.chairs * inputs.sessions
                            * (inputs.session_minutes - chair_slots * chair_cycle)),
        idle_bed_minutes=(inputs.beds * inputs.sessions
                          * (inputs.session_minutes - bed_slots * bed_cycle)))


def extra_sessions_needed(assessment: CapacityAssessment) -> int:
    """Whole extra sessions closing the gap at per-session throughput."""
    if assessment.demand_gap <= 0:
        return 0
    if assessment.per_session_capacity < 1:
        reject("per-session capacity is zero; sessions alone cannot close the gap",
               "zero_session_capacity")
    return _ceil_div(assessment.demand_gap, assessment.per_session_capacity)


def extended_minutes_needed(inputs: CapacityInputs) -> int | None:
    """Smallest per-session extension closing the gap, or None.

    Searched minute by minute (floors make a closed form misleading)
    up to the session-length ceiling; None when staff ceilings or the
    ceiling itself keep demand out of reach however long sessions run.
    """
    if assess(inputs).demand_gap <= 0:
        return 0
    room = MAX_SESSION_MINUTES - inputs.session_minutes
    for extra in range(1, room + 1):
        variant = replace(inputs, session_minutes=inputs.session_minutes + extra)
        if assess(variant).demand_gap <= 0:
            return extra
    return None


@dataclass(frozen=True)
class ScenarioAssessment:
    """A scenario judged against its plan's base assessment."""

    base: CapacityAssessment
    variant: CapacityAssessment
    capacity_gain: int
    usable_gain: Fraction
    closes_gap: bool
    extra_sessions_needed: int  # for the base plan, sessions alone
    extended_minutes_needed: int | None  # for the base plan, minutes alone


def assess_scenario(plan: CapacityPlan, scenario: ScenarioRecord) -> ScenarioAssessment:
    base = assess(plan.inputs)
    variant = assess(scenario_inputs(plan, scenario))
    gain = variant.effective_capacity - base.effective_capacity
    return ScenarioAssessment(
        base=base, variant=variant, capacity_gain=gain,
        usable_gain=gain * plan.inputs.yield_fraction,
        closes_gap=base.demand_gap > 0 and variant.demand_gap <= 0,
        extra_sessions_needed=extra_sessions_needed(base),
        extended_minutes_needed=extended_minutes_needed(plan.inputs))
