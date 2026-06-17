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

from dataclasses import dataclass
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
