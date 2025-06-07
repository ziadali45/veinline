"""Notification store: opening duties and derived assessment."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from conftest import ACTOR, TODAY, refused
from veinline import counselling as co
from veinline.counselling_store import CounsellingStore
from veinline.store import Store


def _open(store: Store, notification_id: str = "N-1",
          trigger: co.NotificationTrigger = co.NotificationTrigger.CONFIRMED_POSITIVE,
          ref: str = "HIV") -> co.DonorNotification:
    note = co.make_notification(notification_id, "D-1", trigger, ref, TODAY,
                                created_by="ignored")
    return CounsellingStore(store).open_notification(note, actor=ACTOR, today=TODAY)


def test_open_notification_audits_and_derives(store_with_donor: Store) -> None:
    stored = _open(store_with_donor)
    assert stored.created_by == ACTOR and stored.due_on == date(2026, 12, 31)
    counselling = CounsellingStore(store_with_donor)
    assert counselling.get_notification("N-1") == stored
    assert counselling.list_notifications(donor_id="D-1") == (stored,)
    assert counselling.list_notifications(trigger=co.NotificationTrigger.DEFERRAL) == ()
    assessment = counselling.assessment("N-1", as_of=TODAY)
    assert assessment.state is co.NotificationState.PENDING
    assert assessment.escalation.next_channel is co.ContactChannel.PHONE
    rows = store_with_donor.query(
        "SELECT action, entity_id FROM audit_log WHERE entity_type = 'notification'")
    assert [(row[0], row[1]) for row in rows] == [("notification.open", "N-1")]


def test_open_notification_refusals(store_with_donor: Store) -> None:
    _open(store_with_donor)
    refused("duplicate_notification", lambda: _open(store_with_donor))
    refused("duplicate_open_notification", lambda: _open(store_with_donor, "N-2"))
    refused("donor_not_found", lambda: CounsellingStore(store_with_donor).open_notification(
        co.make_notification("N-3", "D-404", co.NotificationTrigger.DEFERRAL, "DEF-1",
                             TODAY, created_by=ACTOR), actor=ACTOR, today=TODAY))
    refused("notification_not_found",
            lambda: CounsellingStore(store_with_donor).get_notification("N-404"))
    refused("blank_actor", lambda: CounsellingStore(store_with_donor).open_notification(
        co.make_notification("N-4", "D-1", co.NotificationTrigger.DEFERRAL, "DEF-1",
                             TODAY, created_by=ACTOR), actor=" ", today=TODAY))
    # A different reference for the same trigger is a different duty.
    assert _open(store_with_donor, "N-5", ref="HCV").trigger_ref == "HCV"


def _attempt(store: Store, number: int, outcome: co.AttemptOutcome, *,
             channel: co.ContactChannel = co.ContactChannel.PHONE, day: int = 24,
             notification_id: str = "N-1") -> co.NotificationAttempt:
    attempt = co.NotificationAttempt(f"A-{number}", notification_id,
                                     datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
                                     + timedelta(days=day - 24), channel, outcome, "ignored")
    return CounsellingStore(store).record_attempt(
        attempt, actor=ACTOR, now=datetime(2027, 1, 31, tzinfo=timezone.utc))


def test_attempt_spacing_escalation_and_terminal_guards(store_with_donor: Store) -> None:
    _open(store_with_donor)
    _attempt(store_with_donor, 1, co.AttemptOutcome.NO_ANSWER)
    refused("attempt_too_soon", lambda: _attempt(
        store_with_donor, 2, co.AttemptOutcome.NO_ANSWER, day=25))
    refused("registered_letter_too_early", lambda: _attempt(
        store_with_donor, 2, co.AttemptOutcome.DELIVERED_UNCONFIRMED,
        channel=co.ContactChannel.REGISTERED_LETTER, day=26))
    _attempt(store_with_donor, 2, co.AttemptOutcome.INVALID_CONTACT,
             channel=co.ContactChannel.SMS, day=26)
    refused("invalid_channel_reused", lambda: _attempt(
        store_with_donor, 3, co.AttemptOutcome.INVALID_CONTACT,
        channel=co.ContactChannel.SMS, day=26))
    _attempt(store_with_donor, 3, co.AttemptOutcome.MESSAGE_LEFT, day=26)
    _attempt(store_with_donor, 4, co.AttemptOutcome.NO_ANSWER, day=33)
    _attempt(store_with_donor, 5, co.AttemptOutcome.DELIVERED_UNCONFIRMED,
             channel=co.ContactChannel.REGISTERED_LETTER, day=40)
    # Delivered registered letter still does not tell a positive donor.
    assessment = CounsellingStore(store_with_donor).assessment("N-1", as_of=TODAY)
    assert assessment.state is co.NotificationState.UNREACHABLE
    refused("attempts_exhausted", lambda: _attempt(
        store_with_donor, 6, co.AttemptOutcome.CONTACTED, day=40))


def test_attempt_refusals_and_contacted_terminal(store_with_donor: Store) -> None:
    _open(store_with_donor)
    refused("attempt_before_trigger", lambda: _attempt(
        store_with_donor, 1, co.AttemptOutcome.CONTACTED, day=23))
    _attempt(store_with_donor, 1, co.AttemptOutcome.CONTACTED)
    refused("duplicate_attempt", lambda: _attempt(
        store_with_donor, 1, co.AttemptOutcome.CONTACTED, day=26))
    refused("already_notified", lambda: _attempt(
        store_with_donor, 2, co.AttemptOutcome.CONTACTED, day=26))
    _open(store_with_donor, "N-2", co.NotificationTrigger.DEFERRAL, "DEF-1")
    _attempt(store_with_donor, 3, co.AttemptOutcome.DECLINED, notification_id="N-2")
    refused("notification_declined", lambda: _attempt(
        store_with_donor, 4, co.AttemptOutcome.CONTACTED, day=26, notification_id="N-2"))


def test_session_requires_notification_then_completes(store_with_donor: Store) -> None:
    _open(store_with_donor)
    counselling = CounsellingStore(store_with_donor)
    topics = co.REQUIRED_TOPICS[co.NotificationTrigger.CONFIRMED_POSITIVE]

    def session(number: int, covered: tuple[str, ...]) -> co.CounsellingSession:
        return co.CounsellingSession(f"S-{number}", "N-1",
                                     datetime(2026, 12, 27, 11, tzinfo=timezone.utc),
                                     "ignored", covered, True, "clinic", True)

    now = datetime(2026, 12, 28, tzinfo=timezone.utc)
    refused("counselling_before_notification", lambda: counselling.record_session(
        session(1, topics), actor=ACTOR, now=now))
    _attempt(store_with_donor, 1, co.AttemptOutcome.CONTACTED)
    partial = counselling.record_session(session(1, topics[:-1]), actor=ACTOR, now=now)
    assert partial.counsellor == ACTOR
    assert counselling.assessment("N-1", as_of=TODAY).state is \
        co.NotificationState.AWAITING_COUNSELLING
    counselling.record_session(session(2, topics), actor=ACTOR, now=now)
    assert counselling.assessment("N-1", as_of=TODAY).complete
    refused("counselling_already_complete", lambda: counselling.record_session(
        session(3, topics), actor=ACTOR, now=now))
    refused("future_session", lambda: counselling.record_session(
        session(4, topics), actor=ACTOR, now=datetime(2026, 12, 26, tzinfo=timezone.utc)))
