"""Hospital transfusion committee: cadence, agenda, KPI pack, actions.

The committee is the hospital-side governance loop over transfusion
practice: fixed calendar cadence, standing agenda, an exact KPI
pack for a closed period (wastage, C/T ratio, single-unit rate),
and actions owned until they close. Rates are exact fractions;
a zero denominator is a null rate, never a silent pass.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from itertools import pairwise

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


class ActionPriority(validation.ParseableEnum):
    ROUTINE = "routine"
    HIGH = "high"
    CRITICAL = "critical"


class ActionStatus(validation.ParseableEnum):
    OPEN = "open"
    CLOSED = "closed"


class Escalation(validation.ParseableEnum):
    NONE = "none"
    OWNER = "owner"
    CHAIR = "chair"
    EXECUTIVE = "executive"


# Overdue days escalating owner -> chair -> executive, by priority.
_ESCALATION_DAYS = {
    ActionPriority.ROUTINE: (1, 15, 31),
    ActionPriority.HIGH: (1, 8, 15),
    ActionPriority.CRITICAL: (0, 1, 8),
}
AGE_BUCKETS = ("0_30", "31_60", "61_90", "over_90")


@dataclass(frozen=True)
class CommitteeAction(Noted):
    """One action a quorate meeting raised, owned until it closes."""

    action_id: str
    meeting_id: str
    hospital_id: str
    title: str
    owner: str
    priority: ActionPriority
    opened_on: date
    due_on: date
    status: ActionStatus = ActionStatus.OPEN
    closed_on: date | None = None
    closure_note: str = ""
    actor: str = ""

    @property
    def is_open(self) -> bool:
        return self.status is ActionStatus.OPEN

    def closed_as_of(self, on: date) -> bool:
        """Closed by ``on``; a later closure does not rewrite then."""
        return self.closed_on is not None and self.closed_on <= on


def validate_action(action: CommitteeAction) -> CommitteeAction:
    """Normalise an action, refusing incoherent closure state."""
    if action.due_on < action.opened_on:
        reject("due_on must not be before opened_on", "committee_action_due_before_opened")
    if action.is_open:
        if action.closed_on is not None or action.closure_note.strip():
            reject("an open action carries no closure", "closure_on_open_action")
    else:
        if action.closed_on is None:
            reject("a closed action records when it closed", "closed_on_required")
        if action.closed_on < action.opened_on:
            reject("closed_on must not be before opened_on", "closed_before_opened")
        if not action.closure_note.strip():
            reject("a closed action records how it closed", "closure_note_required")
    return validation.cleaned_record(
        action, action_id=validation.require_identifier,
        meeting_id=validation.require_identifier, hospital_id=validation.require_identifier,
        title=validation.require_text, owner=validation.require_text,
        closure_note=action.closure_note.strip(), actor=action.actor.strip())


@dataclass(frozen=True)
class ActionAgeing:
    """One action aged exactly as of a date, with its escalation."""

    action: CommitteeAction
    age_days: int
    overdue_days: int
    escalation: Escalation
    bucket: str


def age_bucket(age_days: int) -> str:
    for limit, name in ((30, "0_30"), (60, "31_60"), (90, "61_90")):
        if age_days <= limit:
            return name
    return "over_90"


def age_action(action: CommitteeAction, on: date) -> ActionAgeing:
    """Age/escalation as of ``on``; closed actions stop ageing."""
    if on < action.opened_on:
        reject("cannot age an action before it opened", "age_before_opened")
    if action.closed_on is not None and action.closed_on <= on:
        age = (action.closed_on - action.opened_on).days
        overdue = max(0, (action.closed_on - action.due_on).days)
        return ActionAgeing(action, age, overdue, Escalation.NONE, age_bucket(age))
    age, overdue = (on - action.opened_on).days, max(0, (on - action.due_on).days)
    thresholds = zip(_ESCALATION_DAYS[action.priority],
                     (Escalation.OWNER, Escalation.CHAIR, Escalation.EXECUTIVE),
                     strict=True)
    level = Escalation.NONE
    for threshold, candidate in thresholds:
        if overdue > 0 and overdue >= threshold:
            level = candidate
    return ActionAgeing(action, age, overdue, level, age_bucket(age))


@dataclass(frozen=True)
class CommitteeSummary:
    """Governance standing as of a date: latest sitting's KPI pack
    and agenda, exact action rates over actions opened by then."""

    hospital_id: str
    on: date
    cadence: CadenceStatus
    latest_meeting_id: str | None
    latest_quorate: bool | None
    agenda_completeness: Fraction | None
    agenda_missing: tuple[str, ...]
    kpi: KpiPack | None
    actions_total: int
    actions_open: int
    actions_closed: int
    closure_rate: Fraction | None
    on_time_closure_rate: Fraction | None
    overdue: tuple[ActionAgeing, ...]
    ageing_buckets: tuple[tuple[str, int], ...]
    escalations: tuple[tuple[str, int], ...]

    @property
    def reason_codes(self) -> tuple[str, ...]:
        flags = ((self.latest_meeting_id is None, "no_meetings"),
                 (self.cadence.overdue, "meeting_overdue"),
                 (self.latest_quorate is False, "latest_meeting_not_quorate"),
                 (bool(self.agenda_missing), "agenda_incomplete"),
                 (bool(self.overdue), "actions_overdue"))
        codes = [code for flag, code in flags if flag]
        if self.kpi is not None:
            codes.extend(self.kpi.breach_codes)
        return tuple(codes)

    @property
    def needs_attention(self) -> bool:
        return bool(self.reason_codes)


def summarise(hospital_id: str, meetings: tuple[CommitteeMeeting, ...],
              actions: tuple[CommitteeAction, ...], on: date) -> CommitteeSummary:
    """Build the summary; inputs are one hospital's records."""
    held = sorted((m for m in meetings if m.held_on <= on),
                  key=lambda m: (m.held_on, m.meeting_id))
    latest = held[-1] if held else None
    opened = [a for a in actions if a.opened_on <= on]
    closed = [a for a in opened if a.closed_as_of(on)]
    open_actions = [a for a in opened if not a.closed_as_of(on)]
    aged = [age_action(a, on) for a in open_actions]
    overdue = tuple(sorted((a for a in aged if a.overdue_days > 0),
                           key=lambda a: (-a.overdue_days, a.action.action_id)))
    buckets = tuple((n, sum(1 for a in aged if a.bucket == n)) for n in AGE_BUCKETS)
    levels = tuple((lv.value, sum(1 for a in aged if a.escalation is lv))
                   for lv in Escalation if lv is not Escalation.NONE)
    on_time = sum(1 for a in closed if a.closed_on is not None and a.closed_on <= a.due_on)
    return CommitteeSummary(
        hospital_id, on, cadence_status(meetings, on),
        latest.meeting_id if latest else None,
        latest.quorate if latest else None,
        latest.agenda_completeness if latest else None,
        latest.agenda_missing if latest else (),
        latest.kpi if latest else None, len(opened), len(open_actions), len(closed),
        _rate(len(closed), len(opened)), _rate(on_time, len(closed)),
        overdue, buckets, levels)
