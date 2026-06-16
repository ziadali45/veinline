"""Partner notification tasks and counselling completion rates.

Notification, attempt, escalation, and session records live in
veinline.counselling_records and are re-exported here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.counselling_records import (
    _OUTCOME_CHANNELS,
    KNOWN_TOPICS,
    MAX_ATTEMPTS,
    REGISTERED_LETTER_AFTER_ATTEMPTS,
    REQUIRED_TOPICS,
    AttemptOutcome,
    ContactChannel,
    CounsellingSession,
    DonorNotification,
    Escalation,
    NotificationAttempt,
    NotificationTrigger,
    TriggerPolicy,
    attempt_notifies,
    escalation_for,
    make_notification,
    missing_topics,
    notified_at,
    policy_for,
    session_completes,
    validate_attempt,
    validate_notification,
    validate_session,
)
from veinline.failures import reject
from veinline.records import Noted
from veinline.validation import ParseableEnum, cleaned_record, require_identifier
from veinline.validation import exact_rate as _rate

__all__ = [
    "KNOWN_TOPICS",
    "MAX_ATTEMPTS",
    "PARTNER_NOTIFY_WITHIN_DAYS",
    "REGISTERED_LETTER_AFTER_ATTEMPTS",
    "REQUIRED_TOPICS",
    "_OUTCOME_CHANNELS",
    "AttemptOutcome",
    "CompletionRates",
    "ContactChannel",
    "CounsellingSession",
    "DonorNotification",
    "Escalation",
    "NotificationAssessment",
    "NotificationAttempt",
    "NotificationState",
    "NotificationTrigger",
    "PartnerNotificationTask",
    "PartnerTaskStatus",
    "TriggerPolicy",
    "assess",
    "attempt_notifies",
    "completion_rates",
    "escalation_for",
    "make_notification",
    "make_partner_task",
    "missing_topics",
    "notified_at",
    "policy_for",
    "rates_by_trigger",
    "session_completes",
    "validate_attempt",
    "validate_notification",
    "validate_partner_task",
    "validate_session",
]

class PartnerTaskStatus(ParseableEnum):
    PENDING = "pending"
    NOTIFIED = "notified"
    DECLINED = "declined"
    UNREACHABLE = "unreachable"


PARTNER_NOTIFY_WITHIN_DAYS = 14


@dataclass(frozen=True)
class PartnerNotificationTask(Noted):
    """One partner to notify after a confirmed positive (lookback).

    The partner is an opaque reference, never a name, matching how
    recipients are held elsewhere; the donor's own notification is
    the only link back.
    """

    task_id: str
    notification_id: str
    partner_ref: str
    created_on: date
    due_on: date
    status: PartnerTaskStatus = PartnerTaskStatus.PENDING
    resolved_on: date | None = None
    resolved_by: str = ""

    @property
    def is_resolved(self) -> bool:
        return self.status is not PartnerTaskStatus.PENDING

    def is_overdue_on(self, day: date) -> bool:
        """Pending past its due date; the due date itself is in time."""
        return not self.is_resolved and day > self.due_on


def make_partner_task(task_id: str, notification_id: str, partner_ref: str,
                      created_on: date, *, notes: str = "") -> PartnerNotificationTask:
    due = created_on + timedelta(days=PARTNER_NOTIFY_WITHIN_DAYS)
    return validate_partner_task(PartnerNotificationTask(
        task_id, notification_id, partner_ref, created_on, due, notes=notes))


def validate_partner_task(task: PartnerNotificationTask) -> PartnerNotificationTask:
    expected = task.created_on + timedelta(days=PARTNER_NOTIFY_WITHIN_DAYS)
    if task.due_on != expected:
        reject(f"partner task due_on must be {expected.isoformat()}", "partner_due_mismatch")
    if task.is_resolved:
        if task.resolved_on is None or not task.resolved_by.strip():
            reject("a resolved partner task needs when and by whom", "partner_resolution_blank")
        if task.resolved_on < task.created_on:
            reject("resolved_on cannot precede created_on", "partner_resolved_before_created")
    elif task.resolved_on is not None or task.resolved_by.strip():
        reject("a pending partner task carries no resolution", "partner_pending_resolved")
    return cleaned_record(task, task_id=require_identifier,
                          notification_id=require_identifier,
                          partner_ref=require_identifier,
                          resolved_by=task.resolved_by.strip())


class NotificationState(ParseableEnum):
    PENDING = "pending"
    AWAITING_COUNSELLING = "awaiting_counselling"
    AWAITING_PARTNER_TASKS = "awaiting_partner_tasks"
    COMPLETE = "complete"
    DECLINED = "declined"
    UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class NotificationAssessment:
    """One notification judged whole, as of one date."""

    notification: DonorNotification
    state: NotificationState
    notified_at: datetime | None
    attempts_made: int
    escalation: Escalation
    counselling_required: bool
    counselling_complete: bool
    partner_total: int
    partner_resolved: int
    partner_overdue: int
    is_overdue: bool
    days_overdue: int

    @property
    def complete(self) -> bool:
        return self.state is NotificationState.COMPLETE

    @property
    def partner_pending(self) -> int:
        return self.partner_total - self.partner_resolved


def assess(notification: DonorNotification, attempts: Sequence[NotificationAttempt],
           sessions: Sequence[CounsellingSession],
           partner_tasks: Sequence[PartnerNotificationTask], *,
           as_of: date) -> NotificationAssessment:
    """Derive state and overdue-ness; nothing here is stored stale.

    Overdue means incomplete past the trigger deadline -- the due
    date itself is still in time -- except a donor who declined,
    whose refusal closes the chase however late it came. An
    unreachable donor stays overdue: exhaustion is a supervisor
    decision still owed, not a completion.
    """
    told_at = notified_at(attempts, notification.trigger)
    counselled = (not notification.policy.requires_counselling
                  or any(session_completes(s, notification.trigger) for s in sessions))
    resolved = sum(1 for task in partner_tasks if task.is_resolved)
    escalation = escalation_for(notification, tuple(attempts))
    declined = any(a.outcome is AttemptOutcome.DECLINED for a in attempts)
    if told_at is not None and counselled and resolved == len(partner_tasks):
        state = NotificationState.COMPLETE
    elif told_at is not None and not counselled:
        state = NotificationState.AWAITING_COUNSELLING
    elif told_at is not None:
        state = NotificationState.AWAITING_PARTNER_TASKS
    elif declined:
        state = NotificationState.DECLINED
    elif escalation.exhausted:
        state = NotificationState.UNREACHABLE
    else:
        state = NotificationState.PENDING
    overdue = (state not in (NotificationState.COMPLETE, NotificationState.DECLINED)
               and as_of > notification.due_on)
    return NotificationAssessment(
        notification, state, told_at, len(attempts), escalation,
        notification.policy.requires_counselling,
        counselled and told_at is not None, len(partner_tasks), resolved,
        sum(1 for task in partner_tasks if task.is_overdue_on(as_of)), overdue,
        (as_of - notification.due_on).days if overdue else 0)


@dataclass(frozen=True)
class CompletionRates:
    """Exact rates over a set of assessments; None means no denominator."""

    total: int
    notified: int
    completed: int
    declined: int
    unreachable: int
    overdue: int
    notification_rate: Fraction | None
    completion_rate: Fraction | None
    counselling_rate: Fraction | None
    partner_rate: Fraction | None




def completion_rates(assessments: Sequence[NotificationAssessment]) -> CompletionRates:
    """Notification, completion, counselling, and partner rates.

    Counselling is rated only over notified donors whose trigger
    requires it, and partner notification over tasks actually
    opened, so neither denominator is padded by duties never owed.
    """
    notified = [a for a in assessments if a.notified_at is not None]
    owed = [a for a in notified if a.counselling_required]
    partner_total = sum(a.partner_total for a in assessments)
    return CompletionRates(
        total=len(assessments), notified=len(notified),
        completed=sum(1 for a in assessments if a.complete),
        declined=sum(1 for a in assessments if a.state is NotificationState.DECLINED),
        unreachable=sum(1 for a in assessments if a.state is NotificationState.UNREACHABLE),
        overdue=sum(1 for a in assessments if a.is_overdue),
        notification_rate=_rate(len(notified), len(assessments)),
        completion_rate=_rate(sum(1 for a in assessments if a.complete), len(assessments)),
        counselling_rate=_rate(sum(1 for a in owed if a.counselling_complete), len(owed)),
        partner_rate=_rate(sum(a.partner_resolved for a in assessments), partner_total))


def rates_by_trigger(assessments: Sequence[NotificationAssessment]
                     ) -> dict[NotificationTrigger, CompletionRates]:
    """The same rates split by trigger; triggers with none are absent."""
    grouped: dict[NotificationTrigger, list[NotificationAssessment]] = {}
    for item in assessments:
        grouped.setdefault(item.notification.trigger, []).append(item)
    return {trigger: completion_rates(items) for trigger, items in grouped.items()}
