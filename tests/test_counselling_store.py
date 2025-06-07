"""Notification store: opening duties and derived assessment."""

from __future__ import annotations

from datetime import date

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
