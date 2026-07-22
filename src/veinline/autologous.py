"""Autologous predeposit: a patient banks their own blood pre-surgery.

Elective-surgery patients may predeposit units for their own operation
when the expected loss justifies it and the calendar allows: donations
are spaced at least a week apart, the last one lands at least 72 hours
before surgery so plasma volume recovers, and every unit must still be
in date on the operating day. An autologous unit is never crossed over
to another patient -- if it is not transfused back it is discarded,
because the donor was never screened to allogeneic standards and the
labelling promise was "for this patient only". Haemoglobin gates each
donation: predeposit must not anaemise the patient it protects.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.validation import ParseableEnum, cleaned_record, require_identifier

# One predeposit donation a week at most; closer spacing outruns
# erythropoiesis and the haemoglobin gate starts refusing anyway.
MIN_INTERVAL_DAYS = 7
# The last donation must precede surgery by this long so circulating
# volume, if not red-cell mass, is restored before anaesthesia.
LAST_DONATION_BEFORE_SURGERY_DAYS = 3
# Red cells in additive solution keep 42 days; a unit older than that
# on the operating day is not a reserve, it is waste.
UNIT_SHELF_LIFE_DAYS = 42
# Below this haemoglobin a predeposit donation is refused outright.
MIN_HAEMOGLOBIN_G_L = 110
# Programmes cap predeposit: beyond four units the marginal unit is
# almost never transfused and the patient carries the anaemia risk.
MAX_UNITS = 4


class ProgrammeStatus(ParseableEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class AutologousProgramme(Noted):
    """One patient's predeposit plan against a scheduled operation."""

    programme_id: str
    patient_ref: str
    surgery_on: date
    units_requested: int
    enrolled_on: date
    status: ProgrammeStatus = ProgrammeStatus.ACTIVE
    actor: str = ""


def validate_programme(programme: AutologousProgramme) -> AutologousProgramme:
    if not 1 <= programme.units_requested <= MAX_UNITS:
        reject(f"units_requested {programme.units_requested} outside 1..{MAX_UNITS}",
               "autologous_units_out_of_range")
    if programme.surgery_on <= programme.enrolled_on:
        reject("surgery must follow enrolment", "autologous_surgery_not_after_enrolment")
    return cleaned_record(programme, programme_id=require_identifier,
                          patient_ref=require_identifier)


@dataclass(frozen=True)
class DonationSlot:
    """One planned predeposit donation and the unit it would bank."""

    sequence: int
    donate_on: date
    unit_expires_on: date


@dataclass(frozen=True)
class ScheduleAssessment(Reasoned):
    """Whether the calendar can bank the requested units in date."""

    feasible: bool
    slots: tuple[DonationSlot, ...]
    latest_start_on: date


def plan_schedule(programme: AutologousProgramme) -> ScheduleAssessment:
    """Latest-first schedule: bank as late as the rules allow.

    Banking late keeps units freshest on the operating day, so slots
    count backwards from the last permitted donation date. A plan is
    infeasible when the earliest slot would fall before enrolment or
    its unit would expire before surgery; both reasons are named.
    """
    checked = validate_programme(programme)
    last = checked.surgery_on - timedelta(days=LAST_DONATION_BEFORE_SURGERY_DAYS)
    slots = tuple(
        DonationSlot(
            sequence=checked.units_requested - offset,
            donate_on=last - timedelta(days=MIN_INTERVAL_DAYS * offset),
            unit_expires_on=(last - timedelta(days=MIN_INTERVAL_DAYS * offset)
                             + timedelta(days=UNIT_SHELF_LIFE_DAYS)))
        for offset in reversed(range(checked.units_requested)))
    reasons: list[str] = []
    if slots[0].donate_on < checked.enrolled_on:
        reasons.append("insufficient_time_before_surgery")
    if slots[0].unit_expires_on < checked.surgery_on:
        reasons.append("earliest_unit_expires_before_surgery")
    return ScheduleAssessment(
        feasible=not reasons, slots=slots, latest_start_on=slots[0].donate_on,
        reason_codes=tuple(reasons))


def haemoglobin_allows(haemoglobin_g_l: Fraction) -> bool:
    """Exact gate: at the floor a donation may proceed, below it may not."""
    return haemoglobin_g_l >= MIN_HAEMOGLOBIN_G_L


class UnitStatus(ParseableEnum):
    BANKED = "banked"
    TRANSFUSED = "transfused"
    DISCARDED = "discarded"
    EXPIRED = "expired"


# A banked unit has exactly three exits, all terminal. There is no
# transition to general inventory: crossover is not a state this
# module can express, which is the point.
UNIT_TRANSITIONS: dict[UnitStatus, frozenset[UnitStatus]] = {
    UnitStatus.BANKED: frozenset(
        {UnitStatus.TRANSFUSED, UnitStatus.DISCARDED, UnitStatus.EXPIRED}),
    UnitStatus.TRANSFUSED: frozenset(),
    UnitStatus.DISCARDED: frozenset(),
    UnitStatus.EXPIRED: frozenset(),
}


@dataclass(frozen=True)
class AutologousUnit(Noted):
    """One banked predeposit unit, labelled for its patient only."""

    unit_id: str
    programme_id: str
    donated_on: date
    expires_on: date
    haemoglobin_g_l: Fraction
    status: UnitStatus = UnitStatus.BANKED
    actor: str = ""


def bank_unit(unit_id: str, programme: AutologousProgramme, *,
              donated_on: date, haemoglobin_g_l: Fraction,
              existing: tuple[AutologousUnit, ...]) -> AutologousUnit:
    """Bank one donation after every gate the programme imposes."""
    checked = validate_programme(programme)
    if checked.status is not ProgrammeStatus.ACTIVE:
        reject(f"programme {checked.programme_id} is {checked.status.value}",
               "autologous_programme_not_active")
    if len(existing) >= checked.units_requested:
        reject("programme already banked every requested unit",
               "autologous_units_complete")
    if not haemoglobin_allows(haemoglobin_g_l):
        reject(f"haemoglobin {haemoglobin_g_l} g/L below {MIN_HAEMOGLOBIN_G_L}",
               "autologous_haemoglobin_below_floor")
    if donated_on < checked.enrolled_on:
        reject("donation before enrolment", "autologous_donation_before_enrolment")
    last_allowed = checked.surgery_on - timedelta(
        days=LAST_DONATION_BEFORE_SURGERY_DAYS)
    if donated_on > last_allowed:
        reject(f"donation after {last_allowed} is inside the 72-hour window",
               "autologous_donation_too_close_to_surgery")
    if existing:
        previous = max(unit.donated_on for unit in existing)
        if donated_on - previous < timedelta(days=MIN_INTERVAL_DAYS):
            reject(f"donations closer than {MIN_INTERVAL_DAYS} days",
                   "autologous_interval_too_short")
    return AutologousUnit(
        unit_id=require_identifier(unit_id, "unit_id"),
        programme_id=checked.programme_id, donated_on=donated_on,
        expires_on=donated_on + timedelta(days=UNIT_SHELF_LIFE_DAYS),
        haemoglobin_g_l=haemoglobin_g_l)


def transition(unit: AutologousUnit, target: UnitStatus, *,
               on: date) -> AutologousUnit:
    """Move a banked unit to a terminal state, or refuse typed."""
    if target not in UNIT_TRANSITIONS[unit.status]:
        reject(f"unit {unit.unit_id} cannot move {unit.status.value} -> {target.value}",
               "autologous_unit_transition_refused")
    if target is UnitStatus.TRANSFUSED and on > unit.expires_on:
        reject(f"unit {unit.unit_id} expired {unit.expires_on}",
               "autologous_unit_expired")
    if target is UnitStatus.EXPIRED and on <= unit.expires_on:
        reject(f"unit {unit.unit_id} is in date until {unit.expires_on}",
               "autologous_unit_not_expired")
    return replace(unit, status=target)


@dataclass(frozen=True)
class ReserveAssessment(Reasoned):
    """Units usable on a (possibly postponed) operating day."""

    usable: int
    expiring_before: int
    shortfall: int


def assess_reserve(programme: AutologousProgramme,
                   units: tuple[AutologousUnit, ...], *,
                   surgery_on: date) -> ReserveAssessment:
    """Judge the banked reserve against a moved operating day.

    Postponement is where predeposit quietly fails: units banked for
    the original date expire before the new one, and the shortfall
    must be named while re-donation is still possible.
    """
    banked = [unit for unit in units if unit.status is UnitStatus.BANKED]
    usable = sum(1 for unit in banked if unit.expires_on >= surgery_on)
    expiring = len(banked) - usable
    shortfall = max(0, programme.units_requested - usable)
    reasons: list[str] = []
    if expiring:
        reasons.append("units_expire_before_surgery")
    if shortfall:
        reasons.append("reserve_shortfall")
    return ReserveAssessment(usable=usable, expiring_before=expiring,
                             shortfall=shortfall, reason_codes=tuple(reasons))
