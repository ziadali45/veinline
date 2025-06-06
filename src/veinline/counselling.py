"""Donor notification and counselling after a result that matters.

A notification opens for one trigger and completes only when the donor
has been told, counselled where required, and partner tasks resolved.
Deadlines, attempt limits, and escalation are policy stated here once.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from veinline.failures import reject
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
