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
    exact_rate,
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
