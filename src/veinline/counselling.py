"""Donor notification and counselling after a result that matters.

A notification opens for one trigger and completes only when the donor
has been told, counselled where required, and partner tasks resolved.
Deadlines, attempt limits, and escalation are policy stated here once.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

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
