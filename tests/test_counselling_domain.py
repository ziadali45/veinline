"""Notification triggers, deadlines, and channel/outcome rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from fractions import Fraction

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


def _session(trigger, topics=None, *, referral=True, understood=True):
    return co.CounsellingSession(
        "S-1", "N-1", datetime(2026, 12, 27, 11, tzinfo=timezone.utc), "counsellor-1",
        topics if topics is not None else co.REQUIRED_TOPICS[trigger], referral,
        "sexual-health clinic" if referral else "", understood)


@pytest.mark.parametrize("trigger", list(co.NotificationTrigger))
def test_complete_session_needs_every_topic_and_understanding(trigger) -> None:
    full = _session(trigger)
    assert co.validate_session(full) == full
    assert co.session_completes(full, trigger) and co.missing_topics(full, trigger) == ()
    short = _session(trigger, co.REQUIRED_TOPICS[trigger][:-1])
    assert co.missing_topics(short, trigger) == (co.REQUIRED_TOPICS[trigger][-1],)
    assert not co.session_completes(short, trigger)
    assert not co.session_completes(_session(trigger, understood=False), trigger)


def test_session_referral_rule_follows_trigger() -> None:
    positive = co.NotificationTrigger.CONFIRMED_POSITIVE
    assert not co.session_completes(_session(positive, referral=False), positive)
    ferritin = co.NotificationTrigger.FERRITIN_DEFICIENT
    assert co.session_completes(_session(ferritin, referral=False), ferritin)
    refused("referral_without_to", lambda: co.validate_session(
        replace(_session(positive), referral_to=" ")))
    refused("referral_to_without_referral", lambda: co.validate_session(
        replace(_session(ferritin, referral=False), referral_to="gp")))
    refused("unknown_counselling_topic", lambda: co.validate_session(
        _session(positive, ("result_meaning", "small_talk"))))
    refused("duplicate_counselling_topic", lambda: co.validate_session(
        _session(positive, ("diet", "diet"))))
    refused("no_topics_covered", lambda: co.validate_session(_session(positive, ())))


def test_partner_task_lifecycle_rules() -> None:
    task = co.make_partner_task("PT-1", "N-1", "PARTNER-1", ON)
    assert task.due_on == date(2027, 1, 7) and not task.is_resolved
    assert not task.is_overdue_on(date(2027, 1, 7)) and task.is_overdue_on(date(2027, 1, 8))
    done = replace(task, status=co.PartnerTaskStatus.NOTIFIED,
                   resolved_on=date(2027, 1, 20), resolved_by="nurse-1")
    assert co.validate_partner_task(done).is_resolved
    assert not done.is_overdue_on(date(2027, 2, 1))
    refused("partner_due_mismatch",
            lambda: co.validate_partner_task(replace(task, due_on=ON)))
    refused("partner_resolution_blank", lambda: co.validate_partner_task(
        replace(task, status=co.PartnerTaskStatus.DECLINED)))
    refused("partner_resolved_before_created", lambda: co.validate_partner_task(
        replace(done, resolved_on=date(2026, 12, 23))))
    refused("partner_pending_resolved", lambda: co.validate_partner_task(
        replace(task, resolved_by="nurse-1")))


def test_assessment_states_and_exact_overdue() -> None:
    note = _note()  # confirmed positive, due 2026-12-31
    pending = co.assess(note, (), (), (), as_of=date(2026, 12, 31))
    assert pending.state is co.NotificationState.PENDING and not pending.is_overdue
    late = co.assess(note, (), (), (), as_of=date(2027, 1, 3))
    assert late.is_overdue and late.days_overdue == 3
    contacted = (_attempt(1, co.AttemptOutcome.CONTACTED),)
    awaiting = co.assess(note, contacted, (), (), as_of=date(2026, 12, 28))
    assert awaiting.state is co.NotificationState.AWAITING_COUNSELLING
    session = (_session(note.trigger),)
    task = co.make_partner_task("PT-1", "N-1", "PARTNER-1", ON)
    partner = co.assess(note, contacted, session, (task,), as_of=date(2027, 1, 8))
    assert partner.state is co.NotificationState.AWAITING_PARTNER_TASKS
    assert partner.partner_pending == 1 and partner.partner_overdue == 1
    done_task = replace(task, status=co.PartnerTaskStatus.NOTIFIED,
                        resolved_on=date(2027, 1, 8), resolved_by="nurse-1")
    complete = co.assess(note, contacted, session, (done_task,), as_of=date(2027, 2, 1))
    assert complete.complete and not complete.is_overdue and complete.days_overdue == 0
    declined = co.assess(note, (_attempt(1, co.AttemptOutcome.DECLINED),), (), (),
                         as_of=date(2027, 2, 1))
    assert declined.state is co.NotificationState.DECLINED and not declined.is_overdue
    five = tuple(_attempt(i + 1, co.AttemptOutcome.NO_ANSWER) for i in range(5))
    unreachable = co.assess(note, five, (), (), as_of=date(2027, 1, 1))
    assert unreachable.state is co.NotificationState.UNREACHABLE and unreachable.is_overdue


def test_completion_rates_are_exact_fractions() -> None:
    assert co.completion_rates(()).completion_rate is None
    positive, deferral = _note(), _note(co.NotificationTrigger.DEFERRAL)
    contacted = (_attempt(1, co.AttemptOutcome.CONTACTED),)
    letter = (_attempt(1, co.AttemptOutcome.DELIVERED_UNCONFIRMED, co.ContactChannel.LETTER),)
    task = co.make_partner_task("PT-1", "N-1", "PARTNER-1", ON)
    done_task = replace(task, status=co.PartnerTaskStatus.UNREACHABLE,
                        resolved_on=ON, resolved_by="nurse-1")
    items = [
        co.assess(positive, contacted, (_session(positive.trigger),), (done_task, task),
                  as_of=ON),
        co.assess(deferral, letter, (), (), as_of=ON),
        co.assess(_note(co.NotificationTrigger.FERRITIN_DEFICIENT), letter, (), (),
                  as_of=date(2027, 2, 1)),
        co.assess(positive, (), (), (), as_of=ON),
    ]
    rates = co.completion_rates(items)
    assert (rates.total, rates.notified, rates.completed, rates.overdue) == (4, 3, 1, 1)
    assert rates.notification_rate == Fraction(3, 4)
    assert rates.completion_rate == Fraction(1, 4)
    # Counselling owed by the positive and the ferritin donor; one done.
    assert rates.counselling_rate == Fraction(1, 2)
    assert rates.partner_rate == Fraction(1, 2)
    by_trigger = co.rates_by_trigger(items)
    assert by_trigger[co.NotificationTrigger.CONFIRMED_POSITIVE].total == 2
    assert by_trigger[co.NotificationTrigger.DEFERRAL].completion_rate == Fraction(1, 1)
