"""Iron programme enrolment, dosing schedule, and dispensing.

Split from veinline.iron_program, which keeps adherence, ferritin
response, and effectiveness and re-exports these names."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from fractions import Fraction

from veinline.donors import Sex
from veinline.failures import reject
from veinline.ferritin import (
    FREQUENT_DONATIONS_PER_YEAR,
    IronStatus,
    SupplementPlan,
    SupplementPreparation,
    classify_iron,
    require_plausible_ferritin,
    supplement_plan,
    thresholds_for,
)
from veinline.records import Noted
from veinline.validation import require_identifier, require_int_range, require_text

# Tablets leave in four-week packs aligned to enrolment, so the pack
# a donor holds always covers whole weeks of their dose pattern.
PACK_DAYS = 28


MAX_COST_MINOR = 10_000_000


@dataclass(frozen=True)
class EnrolmentDecision:
    """Whether one donor may enrol, and the standing plan if so."""

    eligible: bool
    status: IronStatus
    reason_codes: tuple[str, ...]
    plan: SupplementPlan


def assess_enrolment(ferritin_ng_ml: Fraction, sex: Sex, *,
                     donations_last_year: int) -> EnrolmentDecision:
    """Programme criteria, stated once and applied everywhere.

    Deficient and borderline donors enrol outright. An adequate
    donor enrols only when ferritin is low-adequate (within 20 ng/mL
    of the adequate line, the same band the interval rule uses) and
    donation is frequent, because that donor is spending stores
    faster than diet replaces them. High ferritin never enrols: it
    needs investigation, and iron tablets would mask the cause.
    """
    require_plausible_ferritin(ferritin_ng_ml)
    require_int_range(donations_last_year, "donations_last_year", minimum=0, maximum=52)
    status = classify_iron(ferritin_ng_ml, sex)
    plan = supplement_plan(status)
    if status.at_risk:
        return EnrolmentDecision(True, status, (f"ferritin_{status.value}",), plan)
    if status is IronStatus.HIGH:
        return EnrolmentDecision(False, status, ("ferritin_high_investigate",), plan)
    low_adequate = ferritin_ng_ml < thresholds_for(sex).adequate_from + 20
    frequent = donations_last_year >= FREQUENT_DONATIONS_PER_YEAR
    if low_adequate and frequent:
        return EnrolmentDecision(True, status, ("low_adequate_frequent_donor",), plan)
    reasons = tuple(code for code, holds in
                    (("ferritin_adequate_not_low", not low_adequate),
                     ("donation_not_frequent", not frequent)) if holds)
    return EnrolmentDecision(False, status, reasons, plan)


@dataclass(frozen=True)
class ProgrammeEnrolment(Noted):
    """One donor's course of iron tablets, mirroring its table.

    Costs are exact minor units captured at enrolment: the price of
    one tablet and the fixed per-donor programme cost (assays,
    counselling, administration), so later price moves never rewrite
    what a finished course cost.
    """

    enrolment_id: str
    donor_id: str
    enrolled_on: date
    baseline_ferritin_ng_ml: Fraction
    baseline_status: IronStatus
    preparation: SupplementPreparation
    elemental_iron_mg: int
    doses_per_week: int
    duration_days: int
    tablet_cost_minor: int
    programme_cost_minor: int
    actor: str

    @property
    def ends_on(self) -> date:
        return self.enrolled_on + timedelta(days=self.duration_days - 1)

    @property
    def scheduled_tablets(self) -> int:
        return len(dose_dates(self))

    @property
    def planned_cost_minor(self) -> int:
        """Whole-course cost if every scheduled tablet is dispensed."""
        return self.programme_cost_minor + self.scheduled_tablets * self.tablet_cost_minor

    def cost_minor(self, tablets_dispensed: int) -> int:
        """Cost incurred so far for ``tablets_dispensed`` tablets."""
        return self.programme_cost_minor + tablets_dispensed * self.tablet_cost_minor


def validate_enrolment(enrolment: ProgrammeEnrolment, sex: Sex, *,
                       donations_last_year: int, today: date) -> ProgrammeEnrolment:
    """Return a normalised enrolment, refusing incoherent courses.

    The recorded baseline status must be the status the baseline
    value classifies to for this donor, and the donor must meet the
    enrolment criteria; a course for an ineligible donor is refused
    here, not merely flagged, so the table only holds real courses.
    """
    if enrolment.enrolled_on > today:
        reject(f"enrolled_on {enrolment.enrolled_on.isoformat()} is in the future",
               "future_enrolled_on")
    decision = assess_enrolment(enrolment.baseline_ferritin_ng_ml, sex,
                                donations_last_year=donations_last_year)
    if enrolment.baseline_status is not decision.status:
        reject(f"baseline_status {enrolment.baseline_status.value} does not match "
               f"baseline ferritin ({decision.status.value})", "baseline_status_mismatch")
    if not decision.eligible:
        reject(f"donor does not meet iron programme criteria: "
               f"{', '.join(decision.reason_codes)}", "iron_program_not_eligible")
    if not enrolment.preparation.is_iron_salt:
        reject(f"{enrolment.preparation.value} is not a tablet preparation",
               "preparation_not_iron_salt")
    require_int_range(enrolment.elemental_iron_mg, "elemental_iron_mg", minimum=10, maximum=200)
    require_int_range(enrolment.doses_per_week, "doses_per_week", minimum=1, maximum=7)
    require_int_range(enrolment.duration_days, "duration_days", minimum=PACK_DAYS, maximum=180)
    require_int_range(enrolment.tablet_cost_minor, "tablet_cost_minor",
                      minimum=0, maximum=MAX_COST_MINOR)
    require_int_range(enrolment.programme_cost_minor, "programme_cost_minor",
                      minimum=0, maximum=MAX_COST_MINOR)
    return replace(enrolment,
                   enrolment_id=require_identifier(enrolment.enrolment_id, "enrolment_id"),
                   donor_id=require_identifier(enrolment.donor_id, "donor_id"),
                   actor=require_text(enrolment.actor, "actor"),
                   notes=enrolment.notes.strip())


def dose_offsets(doses_per_week: int) -> tuple[int, ...]:
    """Day offsets of doses inside each 7-day block from enrolment.

    Doses spread as evenly as whole days allow: three a week lands
    on offsets 0, 2, 4 (the alternate-day pattern), two on 0 and 3,
    seven on every day. The pattern anchors to the enrolment date,
    not the calendar week, so every donor's schedule is derivable
    from their enrolment alone.
    """
    require_int_range(doses_per_week, "doses_per_week", minimum=1, maximum=7)
    return tuple(index * 7 // doses_per_week for index in range(doses_per_week))


def dose_dates(enrolment: ProgrammeEnrolment) -> tuple[date, ...]:
    """Every scheduled dose date of the course, in order."""
    offsets = dose_offsets(enrolment.doses_per_week)
    return tuple(enrolment.enrolled_on + timedelta(days=block + offset)
                 for block in range(0, enrolment.duration_days, 7) for offset in offsets
                 if block + offset < enrolment.duration_days)


@dataclass(frozen=True)
class DispenseSlot:
    """One pack in the dispensing schedule."""

    due_on: date
    tablets: int
    cumulative_tablets: int


def dispensing_schedule(enrolment: ProgrammeEnrolment) -> tuple[DispenseSlot, ...]:
    """Exact 28-day packs covering the whole course, last pack short.

    Each pack holds exactly the doses due in its 28 days, so a donor
    who takes every dose runs out on the day the next pack is due —
    never before, and with nothing left over at the end.
    """
    doses = dose_dates(enrolment)
    slots: list[DispenseSlot] = []
    start = enrolment.enrolled_on
    while start <= enrolment.ends_on:
        stop = start + timedelta(days=PACK_DAYS)
        tablets = sum(1 for dose in doses if start <= dose < stop)
        cumulative = (slots[-1].cumulative_tablets if slots else 0) + tablets
        slots.append(DispenseSlot(start, tablets, cumulative))
        start = stop
    return tuple(slots)


@dataclass(frozen=True)
class Dispensing(Noted):
    """One pack handed over, and doses taken since the last visit.

    ``tablets_taken`` is the donor's reported count since the
    previous dispensing (or enrolment for the first pack), so
    adherence sums these increments; it is never a running total
    restated each visit, which would double-count on every sum.
    """

    dispense_id: str
    enrolment_id: str
    dispensed_on: date
    tablets_dispensed: int
    tablets_taken: int
    actor: str


def validate_dispensing(dispensing: Dispensing, enrolment: ProgrammeEnrolment, *,
                        today: date) -> Dispensing:
    """Return a normalised dispensing inside the course window."""
    if dispensing.enrolment_id.strip() != enrolment.enrolment_id:
        reject(f"dispensing names enrolment {dispensing.enrolment_id!r}, "
               f"not {enrolment.enrolment_id}", "dispensing_enrolment_mismatch")
    if dispensing.dispensed_on > today:
        reject(f"dispensed_on {dispensing.dispensed_on.isoformat()} is in the future",
               "future_dispensed_on")
    if not enrolment.enrolled_on <= dispensing.dispensed_on <= enrolment.ends_on:
        reject(f"dispensed_on {dispensing.dispensed_on.isoformat()} is outside the course "
               f"{enrolment.enrolled_on.isoformat()}..{enrolment.ends_on.isoformat()}",
               "dispensing_outside_course")
    require_int_range(dispensing.tablets_dispensed, "tablets_dispensed",
                      minimum=1, maximum=enrolment.scheduled_tablets)
    require_int_range(dispensing.tablets_taken, "tablets_taken",
                      minimum=0, maximum=enrolment.scheduled_tablets)
    return replace(dispensing,
                   dispense_id=require_identifier(dispensing.dispense_id, "dispense_id"),
                   enrolment_id=enrolment.enrolment_id,
                   actor=require_text(dispensing.actor, "actor"),
                   notes=dispensing.notes.strip())


