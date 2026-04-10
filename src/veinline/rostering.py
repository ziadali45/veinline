"""Workforce rostering: shifts, skills, availability, working time.

A roster records one planning period: shifts requiring stated numbers
of named-competency holders, declared availability windows, and the
planner's assignments. Infeasibility (understaffing, unavailability,
lapsed competency, working-time breaches) is reported as named
violations, never refused at recording; only unusable input is.
Arithmetic is exact: whole minutes (sub-minute times refused),
``Fraction`` coverage and fairness variance, and a night shift holds
at least sixty minutes inside 23:00-06:00 UTC. Competency standing
is judged on each shift's start date through the competency ledger.
The work lives in ``rostering_model``, ``rostering_coverage``, and
``rostering_evaluation``; this module is the public facade.
"""

from __future__ import annotations

from veinline.rostering_coverage import (
    NIGHT_SHIFT_MINUTES,
    Fairness,
    RequirementCoverage,
    ShiftCoverage,
    StaffLoad,
    Violation,
    fairness_of,
    is_night_shift,
    night_date,
    night_minutes,
    requirement_coverage,
    shift_coverage,
    staff_loads,
)
from veinline.rostering_evaluation import RosterEvaluation, evaluate_roster
from veinline.rostering_model import (
    MAX_ROSTER_DAYS,
    MAX_SHIFT_MINUTES,
    Roster,
    RosterAssignment,
    RosterBundle,
    RosterShift,
    ShiftRequirement,
    StaffAvailability,
    WorkingTimeRules,
    shift_minutes,
    validate_bundle,
    validate_rules,
)

__all__ = [
    "MAX_ROSTER_DAYS", "MAX_SHIFT_MINUTES", "NIGHT_SHIFT_MINUTES", "Fairness",
    "RequirementCoverage", "Roster", "RosterAssignment", "RosterBundle", "RosterEvaluation",
    "RosterShift", "ShiftCoverage", "ShiftRequirement", "StaffAvailability", "StaffLoad",
    "Violation", "WorkingTimeRules", "evaluate_roster", "fairness_of", "is_night_shift",
    "night_date", "night_minutes", "requirement_coverage", "shift_coverage", "shift_minutes",
    "staff_loads", "validate_bundle", "validate_rules",
]
