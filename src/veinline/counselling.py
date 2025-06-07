"""Donor notification and counselling after a result that matters.

A notification opens for one trigger and completes only when the donor
has been told, counselled where required, and partner tasks resolved.
Deadlines, attempt limits, and escalation are policy stated here once.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_text


class NotificationTrigger(ParseableEnum):
    CONFIRMED_POSITIVE = "confirmed_positive"
    INCIDENTAL_FINDING = "incidental_finding"
    FERRITIN_DEFICIENT = "ferritin_deficient"
    DEFERRAL = "deferral"


@dataclass(frozen=True)
class TriggerPolicy:
    """What one trigger demands: deadline and completion ingredients."""

    notify_within_days: int
    requires_contact: bool  # a delivered letter alone never suffices
    requires_counselling: bool
    requires_referral: bool
    partner_tasks_allowed: bool


_POLICIES = {
    NotificationTrigger.CONFIRMED_POSITIVE: TriggerPolicy(7, True, True, True, True),
    NotificationTrigger.INCIDENTAL_FINDING: TriggerPolicy(30, True, True, True, False),
    NotificationTrigger.FERRITIN_DEFICIENT: TriggerPolicy(30, False, True, False, False),
    NotificationTrigger.DEFERRAL: TriggerPolicy(14, False, False, False, False),
}


def policy_for(trigger: NotificationTrigger) -> TriggerPolicy:
    return _POLICIES[trigger]


@dataclass(frozen=True)
class DonorNotification:
    """One duty to tell one donor one thing, mirroring its table."""

    notification_id: str
    donor_id: str
    trigger: NotificationTrigger
    trigger_ref: str
    triggered_on: date
    due_on: date
    created_by: str
    notes: str = ""

    @property
    def policy(self) -> TriggerPolicy:
        return policy_for(self.trigger)


def make_notification(notification_id: str, donor_id: str, trigger: NotificationTrigger,
                      trigger_ref: str, triggered_on: date, *, created_by: str,
                      notes: str = "") -> DonorNotification:
    """Open a notification; the deadline is derived, never supplied."""
    due = triggered_on + timedelta(days=policy_for(trigger).notify_within_days)
    return validate_notification(DonorNotification(
        notification_id, donor_id, trigger, trigger_ref, triggered_on, due, created_by, notes))


def validate_notification(note: DonorNotification, *, today: date | None = None
                          ) -> DonorNotification:
    expected = note.triggered_on + timedelta(days=note.policy.notify_within_days)
    if note.due_on != expected:
        reject(f"due_on must be {expected.isoformat()} for {note.trigger.value}",
               "notification_due_mismatch")
    if today is not None and note.triggered_on > today:
        reject("triggered_on is in the future", "future_triggered_on")
    return replace(note, notification_id=require_identifier(note.notification_id,
                                                            "notification_id"),
                   donor_id=require_identifier(note.donor_id, "donor_id"),
                   trigger_ref=require_text(note.trigger_ref, "trigger_ref"),
                   created_by=require_text(note.created_by, "actor"), notes=note.notes.strip())


class ContactChannel(ParseableEnum):
    LETTER = "letter"
    REGISTERED_LETTER = "registered_letter"
    PHONE = "phone"
    SMS = "sms"
    EMAIL = "email"
    IN_PERSON = "in_person"


class AttemptOutcome(ParseableEnum):
    CONTACTED = "contacted"
    DECLINED = "declined"
    NO_ANSWER = "no_answer"
    MESSAGE_LEFT = "message_left"
    DELIVERED_UNCONFIRMED = "delivered_unconfirmed"
    INVALID_CONTACT = "invalid_contact"


# A conversation outcome needs a conversational channel; a delivery
# receipt needs a written one. Recording "contacted by letter" would
# let a posted envelope masquerade as a donor who has been told.
_CONVERSATIONAL = frozenset({ContactChannel.PHONE, ContactChannel.IN_PERSON})
_WRITTEN = frozenset({ContactChannel.LETTER, ContactChannel.REGISTERED_LETTER,
                      ContactChannel.SMS, ContactChannel.EMAIL})
_OUTCOME_CHANNELS = {
    AttemptOutcome.CONTACTED: _CONVERSATIONAL, AttemptOutcome.DECLINED: _CONVERSATIONAL,
    AttemptOutcome.NO_ANSWER: frozenset({ContactChannel.PHONE}),
    AttemptOutcome.MESSAGE_LEFT: frozenset({ContactChannel.PHONE}),
    AttemptOutcome.DELIVERED_UNCONFIRMED: _WRITTEN,
    AttemptOutcome.INVALID_CONTACT: frozenset(ContactChannel) - {ContactChannel.IN_PERSON},
}

MAX_ATTEMPTS = 5
REGISTERED_LETTER_AFTER_ATTEMPTS = 3
# Days to wait after the nth unsuccessful attempt before trying again:
# soon enough to stay inside the deadline, spaced enough that five
# attempts are five real chances and not one afternoon of redialling.
_RETRY_DELAY_DAYS = {1: 2, 2: 4, 3: 7, 4: 7}
_URGENT_CHANNELS = (ContactChannel.PHONE, ContactChannel.SMS, ContactChannel.PHONE,
                    ContactChannel.EMAIL, ContactChannel.REGISTERED_LETTER)
_ROUTINE_CHANNELS = (ContactChannel.LETTER, ContactChannel.PHONE, ContactChannel.SMS,
                     ContactChannel.PHONE, ContactChannel.REGISTERED_LETTER)
_ESCALATION_ACTIONS = ("initial_attempt", "retry", "switch_channel", "supervisor_review",
                       "registered_letter")


@dataclass(frozen=True)
class NotificationAttempt:
    """One try at reaching the donor, mirroring its table."""

    attempt_id: str
    notification_id: str
    attempted_at: datetime
    channel: ContactChannel
    outcome: AttemptOutcome
    attempted_by: str
    notes: str = ""


def validate_attempt(attempt: NotificationAttempt) -> NotificationAttempt:
    if attempt.channel not in _OUTCOME_CHANNELS[attempt.outcome]:
        reject(f"{attempt.outcome.value} cannot happen by {attempt.channel.value}",
               "outcome_channel_mismatch")
    require_aware(attempt.attempted_at, message="attempted_at must carry a timezone")
    return replace(attempt, attempt_id=require_identifier(attempt.attempt_id, "attempt_id"),
                   notification_id=require_identifier(attempt.notification_id,
                                                      "notification_id"),
                   attempted_by=require_text(attempt.attempted_by, "actor"),
                   notes=attempt.notes.strip())


def attempt_notifies(attempt: NotificationAttempt, trigger: NotificationTrigger) -> bool:
    """True when this attempt means the donor has been told.

    Contact always tells. An unconfirmed delivery tells only where
    the trigger does not require contact: a ferritin letter may land
    unread, a confirmed positive may not be left to the post.
    """
    if attempt.outcome is AttemptOutcome.CONTACTED:
        return True
    return (attempt.outcome is AttemptOutcome.DELIVERED_UNCONFIRMED
            and not policy_for(trigger).requires_contact)


def notified_at(attempts: Sequence[NotificationAttempt],
                trigger: NotificationTrigger) -> datetime | None:
    """Earliest telling attempt, or None while the donor is untold."""
    telling = [a.attempted_at for a in attempts if attempt_notifies(a, trigger)]
    return min(telling) if telling else None


@dataclass(frozen=True)
class Escalation:
    """Where the chase stands: level, next move, and when it is due."""

    level: int
    attempts_made: int
    attempts_remaining: int
    next_action: str
    next_channel: ContactChannel | None
    next_attempt_on: date | None
    exhausted: bool


def escalation_for(notification: DonorNotification,
                   attempts: tuple[NotificationAttempt, ...]) -> Escalation:
    """Exact escalation from the attempt history of one notification."""
    ordered = sorted(attempts, key=lambda a: (a.attempted_at, a.attempt_id))
    made = len(ordered)
    remaining = max(0, MAX_ATTEMPTS - made)
    if notified_at(ordered, notification.trigger) is not None:
        return Escalation(0, made, remaining, "counselling", None, None, False)
    if any(a.outcome is AttemptOutcome.DECLINED for a in ordered):
        return Escalation(0, made, remaining, "donor_declined", None, None, False)
    if made >= MAX_ATTEMPTS:
        return Escalation(MAX_ATTEMPTS, made, 0, "supervisor_review_unreachable",
                          None, None, True)
    sequence = _URGENT_CHANNELS if notification.policy.requires_contact else _ROUTINE_CHANNELS
    channel = sequence[made]
    last = ordered[-1] if ordered else None
    if last is not None and last.outcome is AttemptOutcome.INVALID_CONTACT:
        # The address or number itself is wrong: trace it before the
        # next try, and never retry through the channel that bounced.
        if channel is last.channel:
            channel = next(c for c in sequence[made:] if c is not last.channel)
        return Escalation(made, made, remaining, "trace_contact_details", channel,
                          last.attempted_at.date(), False)
    retry_on = (last.attempted_at.date() + timedelta(days=_RETRY_DELAY_DAYS[made])
                if last is not None else notification.triggered_on)
    return Escalation(made, made, remaining, _ESCALATION_ACTIONS[made], channel,
                      retry_on, False)


# Topics a complete session must cover, per trigger. A session that
# skips one is recorded honestly as incomplete; it never completes
# the notification by being filed.
REQUIRED_TOPICS: dict[NotificationTrigger, tuple[str, ...]] = {
    NotificationTrigger.CONFIRMED_POSITIVE: (
        "result_meaning", "transmission_risk", "partner_testing", "treatment_referral",
        "future_donation", "confidentiality"),
    NotificationTrigger.INCIDENTAL_FINDING: (
        "result_meaning", "follow_up_testing", "referral_options", "future_donation"),
    NotificationTrigger.FERRITIN_DEFICIENT: (
        "iron_deficiency", "diet", "supplementation", "donation_interval", "recheck"),
    NotificationTrigger.DEFERRAL: (
        "deferral_reason", "duration", "return_criteria", "health_advice"),
}
KNOWN_TOPICS = frozenset(topic for topics in REQUIRED_TOPICS.values() for topic in topics)


@dataclass(frozen=True)
class CounsellingSession:
    """One counselling conversation, mirroring its table.

    ``topics`` is the checklist actually covered; ``referral_to`` is
    where the donor was sent when a referral was made, and must be
    blank when none was, so the pair can never disagree.
    """

    session_id: str
    notification_id: str
    held_at: datetime
    counsellor: str
    topics: tuple[str, ...]
    referral_made: bool
    referral_to: str
    understanding_confirmed: bool
    notes: str = ""


def validate_session(session: CounsellingSession) -> CounsellingSession:
    require_aware(session.held_at, message="held_at must carry a timezone")
    topics = tuple(topic.strip().lower().replace("-", "_") for topic in session.topics)
    if not topics:
        reject("a counselling session must cover at least one topic", "no_topics_covered")
    unknown = [topic for topic in topics if topic not in KNOWN_TOPICS]
    if unknown:
        reject(f"unknown counselling topics: {', '.join(sorted(set(unknown)))}",
               "unknown_counselling_topic")
    if len(set(topics)) != len(topics):
        reject("counselling topics must not repeat", "duplicate_counselling_topic")
    referral_to = session.referral_to.strip()
    if session.referral_made and not referral_to:
        reject("a made referral must name where the donor was referred", "referral_without_to")
    if referral_to and not session.referral_made:
        reject("referral_to without a made referral", "referral_to_without_referral")
    return replace(session, session_id=require_identifier(session.session_id, "session_id"),
                   notification_id=require_identifier(session.notification_id,
                                                      "notification_id"),
                   counsellor=require_text(session.counsellor, "actor"), topics=topics,
                   referral_to=referral_to, notes=session.notes.strip())


def missing_topics(session: CounsellingSession,
                   trigger: NotificationTrigger) -> tuple[str, ...]:
    """Required topics this session did not cover, in policy order."""
    return tuple(topic for topic in REQUIRED_TOPICS[trigger] if topic not in session.topics)


def session_completes(session: CounsellingSession, trigger: NotificationTrigger) -> bool:
    """True when one session discharges the counselling duty.

    Every required topic, confirmed understanding, and -- where the
    trigger demands it -- a referral actually made. Anything less is
    a partial session the donor is still owed the rest of.
    """
    if missing_topics(session, trigger) or not session.understanding_confirmed:
        return False
    return session.referral_made or not policy_for(trigger).requires_referral


class PartnerTaskStatus(ParseableEnum):
    PENDING = "pending"
    NOTIFIED = "notified"
    DECLINED = "declined"
    UNREACHABLE = "unreachable"


PARTNER_NOTIFY_WITHIN_DAYS = 14


@dataclass(frozen=True)
class PartnerNotificationTask:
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
    notes: str = ""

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
    return replace(task, task_id=require_identifier(task.task_id, "task_id"),
                   notification_id=require_identifier(task.notification_id, "notification_id"),
                   partner_ref=require_identifier(task.partner_ref, "partner_ref"),
                   resolved_by=task.resolved_by.strip(), notes=task.notes.strip())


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


def _rate(numerator: int, denominator: int) -> Fraction | None:
    return Fraction(numerator, denominator) if denominator else None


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
