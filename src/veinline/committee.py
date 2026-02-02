"""Hospital transfusion committee: cadence, agenda, KPI pack, actions.

The committee is the hospital-side governance loop over transfusion
practice: fixed calendar cadence, standing agenda, an exact KPI
pack for a closed period (wastage, C/T ratio, single-unit rate),
and actions owned until they close. Rates are exact fractions;
a zero denominator is a null rate, never a silent pass.
"""

from __future__ import annotations

import calendar
from itertools import pairwise
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline import validation
from veinline.failures import reject
from veinline.records import Noted

CADENCE_MONTHS = (1, 2, 3, 6)
STANDING_AGENDA = ("kpi_pack", "wastage_review", "incidents",
                   "audit_actions", "policy_review")
MAX_AGENDA_ITEMS = 20
MAX_COUNT = 1_000_000
# KPI policy: wastage over 1/20, C/T over 2, or single-unit under
# 1/2 each raise a breach code for the committee to answer.
WASTAGE_CEILING = Fraction(1, 20)
CT_RATIO_CEILING = Fraction(2, 1)
SINGLE_UNIT_FLOOR = Fraction(1, 2)


def add_months(day: date, months: int) -> date:
    """``day`` shifted whole calendar months, clamping the day.

    The shift is computed from the original date in one step, so
    31 Jan + 2 months is 31 Mar, not the 28 Mar that iterating a
    clamped February would drift to.
    """
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    clamped = min(day.day, calendar.monthrange(year, month)[1])
    return date(year, month, clamped)


@dataclass(frozen=True)
class KpiPack:
    """Exact committee indicators from one period's presented counts."""

    issued_units: int
    wasted_units: int
    crossmatched_units: int
    transfused_units: int
    transfusion_episodes: int
    single_unit_episodes: int

    @property
    def wastage_rate(self) -> Fraction | None:
        return _rate(self.wasted_units, self.issued_units)

    @property
    def ct_ratio(self) -> Fraction | None:
        return _rate(self.crossmatched_units, self.transfused_units)

    @property
    def single_unit_rate(self) -> Fraction | None:
        return _rate(self.single_unit_episodes, self.transfusion_episodes)

    @property
    def breach_codes(self) -> tuple[str, ...]:
        codes = []
        if self.wastage_rate is not None and self.wastage_rate > WASTAGE_CEILING:
            codes.append("wastage_above_ceiling")
        if self.ct_ratio is not None and self.ct_ratio > CT_RATIO_CEILING:
            codes.append("ct_ratio_above_ceiling")
        if self.single_unit_rate is not None and self.single_unit_rate < SINGLE_UNIT_FLOOR:
            codes.append("single_unit_below_floor")
        return tuple(codes)


def _rate(numerator: int, denominator: int) -> Fraction | None:
    return None if denominator == 0 else Fraction(numerator, denominator)


@dataclass(frozen=True)
class CommitteeMeeting(Noted):
    """One sitting and its KPI pack; below quorum it is not quorate,
    and the store refuses to raise actions from such a sitting."""

    meeting_id: str
    hospital_id: str
    held_on: date
    cadence_months: int
    chair: str
    attendees: int
    quorum: int
    agenda_items: tuple[str, ...]
    period_start: date
    period_end: date
    issued_units: int = 0
    wasted_units: int = 0
    crossmatched_units: int = 0
    transfused_units: int = 0
    transfusion_episodes: int = 0
    single_unit_episodes: int = 0
    actor: str = ""

    @property
    def quorate(self) -> bool:
        return self.attendees >= self.quorum

    @property
    def next_due_on(self) -> date:
        return add_months(self.held_on, self.cadence_months)

    @property
    def agenda_missing(self) -> tuple[str, ...]:
        return tuple(item for item in STANDING_AGENDA if item not in self.agenda_items)

    @property
    def agenda_completeness(self) -> Fraction:
        present = len(STANDING_AGENDA) - len(self.agenda_missing)
        return Fraction(present, len(STANDING_AGENDA))

    @property
    def kpi(self) -> KpiPack:
        return KpiPack(self.issued_units, self.wasted_units, self.crossmatched_units,
                       self.transfused_units, self.transfusion_episodes,
                       self.single_unit_episodes)


def validate_meeting(meeting: CommitteeMeeting) -> CommitteeMeeting:
    """Return a normalised meeting, refusing an incoherent pack."""
    if meeting.cadence_months not in CADENCE_MONTHS:
        reject(f"cadence_months must be one of {CADENCE_MONTHS}", "bad_committee_cadence")
    validation.require_int_range(meeting.quorum, "quorum", minimum=1, maximum=100)
    validation.require_int_range(meeting.attendees, "attendees", minimum=0, maximum=500)
    agenda = tuple(validation.require_identifier(item, "agenda_item")
                   for item in meeting.agenda_items)
    if len(agenda) > MAX_AGENDA_ITEMS:
        reject(f"a meeting carries at most {MAX_AGENDA_ITEMS} agenda items",
               "too_many_agenda_items")
    if len(set(agenda)) != len(agenda):
        reject("agenda items must not repeat", "duplicate_agenda_item")
    if meeting.period_end < meeting.period_start:
        reject("period_end must not be before period_start", "committee_period_inverted")
    if meeting.period_end >= meeting.held_on:
        reject("the KPI period must close before the meeting reviews it",
               "committee_period_not_closed")
    counts = ("issued_units", "wasted_units", "crossmatched_units", "transfused_units",
              "transfusion_episodes", "single_unit_episodes")
    for field in counts:
        validation.require_int_range(getattr(meeting, field), field,
                                     minimum=0, maximum=MAX_COUNT)
    if meeting.wasted_units > meeting.issued_units:
        reject("wasted_units cannot exceed issued_units", "wasted_exceeds_issued")
    if meeting.single_unit_episodes > meeting.transfusion_episodes:
        reject("single_unit_episodes cannot exceed transfusion_episodes",
               "single_unit_exceeds_episodes")
    if meeting.transfusion_episodes > meeting.transfused_units:
        reject("each episode transfuses at least one unit",
               "episodes_exceed_transfused")
    return validation.cleaned_record(
        meeting, meeting_id=validation.require_identifier,
        hospital_id=validation.require_identifier, chair=validation.require_text,
        agenda_items=agenda, actor=meeting.actor.strip())

@dataclass(frozen=True)
class CadenceStatus:
    """Whether the committee actually met as often as it promised.

    Expected sittings are the cadence slots anchored on the first
    meeting up to the as-of date; extra sittings never push
    compliance past one. A gap is late when the next sitting fell
    after the previous sitting's cadence date, exactly.
    """

    meetings_held: int
    expected_meetings: int
    latest_held_on: date | None
    next_due_on: date | None
    days_overdue: int
    late_gaps: int
    max_gap_days: int

    @property
    def compliance(self) -> Fraction | None:
        if not self.expected_meetings:
            return None
        return Fraction(min(self.meetings_held, self.expected_meetings),
                        self.expected_meetings)

    @property
    def overdue(self) -> bool:
        return self.days_overdue > 0


def cadence_status(meetings: tuple[CommitteeMeeting, ...], on: date) -> CadenceStatus:
    """Cadence judged as of ``on``; later sittings do not count yet."""
    held = sorted((item for item in meetings if item.held_on <= on),
                  key=lambda item: (item.held_on, item.meeting_id))
    if not held:
        return CadenceStatus(0, 0, None, None, 0, 0, 0)
    latest = held[-1]
    expected, slot = 0, 0
    while add_months(held[0].held_on, slot * latest.cadence_months) <= on:
        expected += 1
        slot += 1
    gaps = [(later.held_on - earlier.held_on).days
            for earlier, later in pairwise(held)]
    late = sum(1 for earlier, later in pairwise(held)
               if later.held_on > add_months(earlier.held_on, earlier.cadence_months))
    return CadenceStatus(len(held), expected, latest.held_on, latest.next_due_on,
                         max(0, (on - latest.next_due_on).days), late,
                         max(gaps, default=0))
