"""Prescribed shortage actions per alert level, and recorded actions.

Each level prescribes playbook actions (donor appeals, inter-site
transfers, hospital notification, elective triage) with an owner and
cadence; recording an action outside the level's playbook is refused
by the store. Hospital-facing actions carry the hospital, channel,
and acknowledgement -- together they are the communication log.
Cover and alert levels live in ``veinline.shortage_cover``;
assessments and transfers in ``veinline.shortage``, which re-exports
the public names here so existing callers keep working.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline import validation
from veinline.failures import reject
from veinline.records import Noted
from veinline.shortage_cover import AlertLevel

MAX_ACTION_UNITS = 1_000_000


class ActionKind(validation.ParseableEnum):
    ROUTINE_STOCKTAKE = "routine_stocktake"
    TARGETED_GROUP_APPEAL = "targeted_group_appeal"
    DONOR_APPEAL = "donor_appeal"
    INTER_SITE_TRANSFER = "inter_site_transfer"
    HOSPITAL_NOTIFICATION = "hospital_notification"
    ELECTIVE_TRIAGE_REVIEW = "elective_triage_review"
    ELECTIVE_DEFERRAL = "elective_deferral"
    EMERGENCY_STOCK_REVIEW = "emergency_stock_review"
    STAND_DOWN_NOTICE = "stand_down_notice"

    @property
    def moves_units(self) -> bool:
        """Appeals and transfers are counted in whole units sought."""
        return self in (ActionKind.TARGETED_GROUP_APPEAL, ActionKind.DONOR_APPEAL,
                        ActionKind.INTER_SITE_TRANSFER)

    @property
    def is_communication(self) -> bool:
        """Hospital-facing entries form the communication log."""
        return self in (ActionKind.HOSPITAL_NOTIFICATION, ActionKind.STAND_DOWN_NOTICE)


@dataclass(frozen=True)
class PlaybookStep:
    """One prescribed action: who owns it and how often it repeats."""

    kind: ActionKind
    owner: str
    cadence_hours: int
    guidance: str


def _step(kind: ActionKind, owner: str, cadence: int, guidance: str) -> PlaybookStep:
    return PlaybookStep(kind, owner, cadence, guidance)


PLAYBOOK: dict[AlertLevel, tuple[PlaybookStep, ...]] = {
    AlertLevel.GREEN: (
        _step(ActionKind.ROUTINE_STOCKTAKE, "inventory lead", 24,
              "daily stocktake; no appeal, transfer, or triage change"),
        _step(ActionKind.STAND_DOWN_NOTICE, "transfusion manager", 24,
              "tell hospitals the alert is stood down and electives proceed"),
    ),
    AlertLevel.AMBER: (
        _step(ActionKind.TARGETED_GROUP_APPEAL, "donor recruitment", 24,
              "appeal to donors of the short group for the units_to_green gap"),
        _step(ActionKind.INTER_SITE_TRANSFER, "inventory lead", 12,
              "request transfer of the units_to_green gap from a green site"),
        _step(ActionKind.HOSPITAL_NOTIFICATION, "transfusion manager", 24,
              "notify hospitals of amber cover and elective review threshold"),
        _step(ActionKind.ELECTIVE_TRIAGE_REVIEW, "transfusion practitioner", 24,
              "consultant-review elective cases needing over 2 units of the cell"),
        _step(ActionKind.ROUTINE_STOCKTAKE, "inventory lead", 12,
              "stocktake twice daily until the exit threshold clears"),
    ),
    AlertLevel.RED: (
        _step(ActionKind.DONOR_APPEAL, "donor recruitment", 12,
              "general donor appeal plus targeted recall of the short group"),
        _step(ActionKind.TARGETED_GROUP_APPEAL, "donor recruitment", 12,
              "direct recall of lapsed donors of the short group"),
        _step(ActionKind.INTER_SITE_TRANSFER, "inventory lead", 6,
              "urgent transfer request; escalate unfilled after 6 hours"),
        _step(ActionKind.HOSPITAL_NOTIFICATION, "transfusion manager", 12,
              "notify hospitals of red cover, deferral rule, and next update"),
        _step(ActionKind.ELECTIVE_DEFERRAL, "transfusion practitioner", 12,
              "defer non-urgent elective cases needing the short cell"),
        _step(ActionKind.EMERGENCY_STOCK_REVIEW, "transfusion manager", 6,
              "review emergency stock and universal-group substitution"),
    ),
}


def playbook_for(level: AlertLevel) -> tuple[PlaybookStep, ...]:
    return PLAYBOOK[level]


def prescribed_kinds(level: AlertLevel) -> tuple[ActionKind, ...]:
    return tuple(step.kind for step in PLAYBOOK[level])


def missing_actions(level: AlertLevel,
                    recorded: tuple[ActionKind, ...]) -> tuple[ActionKind, ...]:
    """Prescribed kinds with no recorded action yet, playbook order."""
    done = set(recorded)
    return tuple(kind for kind in prescribed_kinds(level) if kind not in done)


@dataclass(frozen=True)
class ElectiveGuidance:
    """Elective triage rule for a level; urgent work always proceeds."""

    decision: str  # proceed, consultant_review, defer_non_urgent
    review_above_units: int | None  # None: no review threshold applies
    guidance: str


ELECTIVE_GUIDANCE: dict[AlertLevel, ElectiveGuidance] = {
    AlertLevel.GREEN: ElectiveGuidance(
        "proceed", None, "elective cases proceed without shortage review"),
    AlertLevel.AMBER: ElectiveGuidance(
        "consultant_review", 2,
        "elective cases needing over 2 units of the cell need consultant review"),
    AlertLevel.RED: ElectiveGuidance(
        "defer_non_urgent", 0,
        "defer non-urgent elective cases needing the cell; urgent and "
        "emergency cases proceed and are reviewed after issue"),
}


def elective_guidance(level: AlertLevel) -> ElectiveGuidance:
    return ELECTIVE_GUIDANCE[level]


@dataclass(frozen=True, kw_only=True)
class ShortageAction(Noted):
    """One recorded playbook action against an assessment.

    Hospital-facing kinds carry the hospital, channel, and whether
    the hospital acknowledged; together they are the communication
    log. Other kinds must leave those fields empty, and unit-moving
    kinds must state whole units, so the log cannot blur an appeal
    for 10 units into a phone call.
    """

    action_id: str
    assessment_id: str
    kind: ActionKind
    units: int = 0  # units appealed for / requested / moved
    hospital_name: str = ""
    channel: str = ""  # phone, email, portal, meeting
    acknowledged: bool = False
    recorded_at: datetime
    actor: str


CHANNELS = frozenset({"phone", "email", "portal", "meeting"})


def validate_action(action: ShortageAction) -> ShortageAction:
    """Cross-field rules for one action; level fit is the store's."""
    validation.require_int_range(action.units, "units", minimum=0, maximum=MAX_ACTION_UNITS)
    hospital = action.hospital_name.strip()
    channel = action.channel.strip().lower()
    if action.kind.moves_units and action.units < 1:
        reject(f"{action.kind.value} must state whole units sought", "units_required")
    if not action.kind.moves_units and action.units:
        reject(f"{action.kind.value} does not move units; units must be 0",
               "units_not_applicable")
    if action.kind.is_communication:
        if not hospital:
            reject("hospital communication must name the hospital", "hospital_required")
        if channel not in CHANNELS:
            known = ", ".join(sorted(CHANNELS))
            reject(f"channel {action.channel!r} is not one of {known}", "unknown_channel")
    elif hospital or channel or action.acknowledged:
        reject("only hospital communication carries hospital/channel/acknowledged",
               "communication_fields_not_applicable")
    return validation.cleaned_record(
        action, action_id=validation.require_identifier,
        assessment_id=validation.require_identifier,
        actor=validation.require_text, hospital_name=hospital, channel=channel)

