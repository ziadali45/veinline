"""Notification triggers, deadlines, and channel/outcome rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from conftest import refused
from veinline import counselling as co

ON = date(2026, 12, 24)


@pytest.mark.parametrize(("trigger", "due", "flags"), [
    (co.NotificationTrigger.CONFIRMED_POSITIVE, date(2026, 12, 31), (True, True, True, True)),
    (co.NotificationTrigger.INCIDENTAL_FINDING, date(2027, 1, 23), (True, True, True, False)),
    (co.NotificationTrigger.FERRITIN_DEFICIENT, date(2027, 1, 23), (False, True, False, False)),
    (co.NotificationTrigger.DEFERRAL, date(2027, 1, 7), (False, False, False, False)),
])
def test_trigger_policy_and_derived_deadline(trigger, due, flags) -> None:
    note = co.make_notification("N-1", "D-1", trigger, "REF-1", ON, created_by=" nurse-1 ")
    assert note.due_on == due and note.created_by == "nurse-1"
    policy = co.policy_for(trigger)
    assert (policy.requires_contact, policy.requires_counselling, policy.requires_referral,
            policy.partner_tasks_allowed) == flags


def test_notification_refusals() -> None:
    note = co.make_notification("N-1", "D-1", co.NotificationTrigger.DEFERRAL, "DEF-1", ON,
                                created_by="nurse-1")
    refused("notification_due_mismatch",
            lambda: co.validate_notification(replace(note, due_on=ON)))
    refused("future_triggered_on",
            lambda: co.validate_notification(note, today=date(2026, 12, 23)))
    refused("blank_trigger_ref", lambda: co.make_notification(
        "N-2", "D-1", co.NotificationTrigger.DEFERRAL, " ", ON, created_by="nurse-1"))
    refused("invalid_notification_id", lambda: co.make_notification(
        "N 2", "D-1", co.NotificationTrigger.DEFERRAL, "DEF-1", ON, created_by="nurse-1"))


@pytest.mark.parametrize(("outcome", "channels"), [
    (co.AttemptOutcome.CONTACTED, {co.ContactChannel.PHONE, co.ContactChannel.IN_PERSON}),
    (co.AttemptOutcome.DECLINED, {co.ContactChannel.PHONE, co.ContactChannel.IN_PERSON}),
    (co.AttemptOutcome.NO_ANSWER, {co.ContactChannel.PHONE}),
    (co.AttemptOutcome.MESSAGE_LEFT, {co.ContactChannel.PHONE}),
    (co.AttemptOutcome.DELIVERED_UNCONFIRMED,
     {co.ContactChannel.LETTER, co.ContactChannel.REGISTERED_LETTER, co.ContactChannel.SMS,
      co.ContactChannel.EMAIL}),
    (co.AttemptOutcome.INVALID_CONTACT, set(co.ContactChannel) - {co.ContactChannel.IN_PERSON}),
])
def test_outcome_channel_matrix_is_exact(outcome, channels) -> None:
    assert co._OUTCOME_CHANNELS[outcome] == channels


def _note(trigger=co.NotificationTrigger.CONFIRMED_POSITIVE):
    return co.make_notification("N-1", "D-1", trigger, "HIV", ON, created_by="nurse-1")


def _attempt(number, outcome, channel=co.ContactChannel.PHONE, day=24):
    return co.NotificationAttempt(f"A-{number}", "N-1",
                                  datetime(2026, 12, day, 10, tzinfo=timezone.utc),
                                  channel, outcome, "nurse-1")


def test_attempt_validation_and_who_has_been_told() -> None:
    letter = _attempt(1, co.AttemptOutcome.DELIVERED_UNCONFIRMED, co.ContactChannel.LETTER)
    assert co.validate_attempt(letter) == letter
    refused("outcome_channel_mismatch", lambda: co.validate_attempt(
        _attempt(2, co.AttemptOutcome.CONTACTED, co.ContactChannel.LETTER)))
    refused("naive_datetime", lambda: co.validate_attempt(
        replace(letter, attempted_at=letter.attempted_at.replace(tzinfo=None))))
    # A delivered letter tells a ferritin donor, never a positive one.
    assert not co.attempt_notifies(letter, co.NotificationTrigger.CONFIRMED_POSITIVE)
    assert co.attempt_notifies(letter, co.NotificationTrigger.FERRITIN_DEFICIENT)
    contacted = _attempt(3, co.AttemptOutcome.CONTACTED, day=26)
    assert co.notified_at((letter, contacted),
                          co.NotificationTrigger.CONFIRMED_POSITIVE) == contacted.attempted_at
    assert co.notified_at((letter,), co.NotificationTrigger.CONFIRMED_POSITIVE) is None


@pytest.mark.parametrize(("made", "action", "channel", "retry"), [
    (0, "initial_attempt", co.ContactChannel.PHONE, date(2026, 12, 24)),
    (1, "retry", co.ContactChannel.SMS, date(2026, 12, 26)),
    (2, "switch_channel", co.ContactChannel.PHONE, date(2026, 12, 28)),
    (3, "supervisor_review", co.ContactChannel.EMAIL, date(2026, 12, 31)),
    (4, "registered_letter", co.ContactChannel.REGISTERED_LETTER, date(2026, 12, 31)),
])
def test_escalation_ladder_is_exact(made, action, channel, retry) -> None:
    attempts = tuple(_attempt(i + 1, co.AttemptOutcome.NO_ANSWER) for i in range(made))
    esc = co.escalation_for(_note(), attempts)
    assert (esc.level, esc.next_action, esc.next_channel, esc.next_attempt_on) == \
        (made, action, channel, retry)
    assert esc.attempts_remaining == 5 - made and not esc.exhausted


def test_escalation_terminal_and_invalid_contact() -> None:
    five = tuple(_attempt(i + 1, co.AttemptOutcome.NO_ANSWER) for i in range(5))
    esc = co.escalation_for(_note(), five)
    assert esc.exhausted and esc.next_action == "supervisor_review_unreachable"
    assert esc.next_channel is None and esc.attempts_remaining == 0
    declined = co.escalation_for(_note(), (_attempt(1, co.AttemptOutcome.DECLINED),))
    assert declined.next_action == "donor_declined" and declined.next_attempt_on is None
    told = co.escalation_for(_note(), (_attempt(1, co.AttemptOutcome.CONTACTED),))
    assert told.next_action == "counselling"
    bounced = _attempt(1, co.AttemptOutcome.INVALID_CONTACT, co.ContactChannel.SMS)
    esc = co.escalation_for(_note(), (bounced,))
    assert esc.next_action == "trace_contact_details"
    assert esc.next_channel is co.ContactChannel.PHONE  # never the bounced channel
    assert esc.next_attempt_on == ON
    routine = co.escalation_for(_note(co.NotificationTrigger.DEFERRAL), ())
    assert routine.next_channel is co.ContactChannel.LETTER
