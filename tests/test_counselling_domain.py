"""Notification triggers, deadlines, and channel/outcome rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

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
