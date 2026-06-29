"""Transfusion committee actions, ageing, and summary.

Meetings and cadence live in veinline.committee_meetings and are
re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from veinline import validation
from veinline.committee_meetings import (
    CADENCE_MONTHS,
    CT_RATIO_CEILING,
    MAX_AGENDA_ITEMS,
    MAX_COUNT,
    SINGLE_UNIT_FLOOR,
    STANDING_AGENDA,
    WASTAGE_CEILING,
    CadenceStatus,
    CommitteeMeeting,
    KpiPack,
    cadence_status,
    validate_meeting,
)
from veinline.failures import reject
from veinline.records import Noted
from veinline.timeutil import add_months
from veinline.validation import exact_rate as _rate

__all__ = [
    "AGE_BUCKETS",
    "CADENCE_MONTHS",
    "CT_RATIO_CEILING",
    "MAX_AGENDA_ITEMS",
    "MAX_COUNT",
    "SINGLE_UNIT_FLOOR",
    "STANDING_AGENDA",
    "WASTAGE_CEILING",
    "ActionAgeing",
    "ActionPriority",
    "ActionStatus",
    "CadenceStatus",
    "CommitteeAction",
    "CommitteeMeeting",
    "CommitteeSummary",
    "Escalation",
    "KpiPack",
    "add_months",
    "age_action",
    "age_bucket",
    "cadence_status",
    "summarise",
    "validate_action",
    "validate_meeting",
]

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
