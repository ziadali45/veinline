"""Persistence for donor notification and counselling.

Writes run their rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor who becomes the
attribution. State, overdue-ness, and rates are derived on read from
attempts, sessions, and partner tasks, so they can never go stale.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import TypeVar

from veinline import counselling as co
from veinline.failures import block
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import utc_now

ChildT = TypeVar("ChildT")


class CounsellingStore(Repository):
    """Notifications, attempts, sessions, and partner tasks."""

    def get_notification(self, notification_id: str) -> co.DonorNotification:
        return self._get("donor_notifications", notification_id.strip(),
                         "notification_not_found", co.DonorNotification)

    def open_notification(self, notification: co.DonorNotification, *, actor: str,
                          today: date | None = None) -> co.DonorNotification:
        """Open one duty to tell a registered donor one thing.

        The same trigger reference may not be opened twice while the
        first duty is still live: two chase lists for one result is
        how a donor gets told twice and counselled never.
        """
        with self._write(actor) as opener:
            self._store.get_donor(notification.donor_id.strip())
            stored = co.validate_notification(replace(notification, created_by=opener),
                                              today=today or utc_now().date())
            self._require_new("donor_notifications", stored.notification_id,
                              "duplicate_notification")
            for existing in self._same_duty(stored):
                state = self.assessment(existing.notification_id,
                                        as_of=stored.triggered_on).state
                if state not in (co.NotificationState.COMPLETE, co.NotificationState.DECLINED):
                    block(f"{stored.trigger.value} {stored.trigger_ref} already open as "
                          f"{existing.notification_id} for {stored.donor_id}",
                          "duplicate_open_notification")
            self._insert("donor_notifications", stored)
            self._audit_event(opener, "notification.open", stored.notification_id,
                              f"{stored.donor_id} {stored.trigger.value} "
                              f"{stored.trigger_ref} due {stored.due_on.isoformat()}")
        return stored

    def _same_duty(self, stored: co.DonorNotification) -> tuple[co.DonorNotification, ...]:
        rows = self._query(
            "SELECT * FROM donor_notifications WHERE donor_id = ? AND trigger = ?"
            " AND trigger_ref = ? ORDER BY notification_id",
            (stored.donor_id, stored.trigger.value, stored.trigger_ref))
        return tuple(from_row(co.DonorNotification, row) for row in rows)

    def list_notifications(self, *, donor_id: str | None = None,
                           trigger: co.NotificationTrigger | None = None,
                           limit: int = 100, offset: int = 0
                           ) -> tuple[co.DonorNotification, ...]:
        if donor_id is not None:
            self._store.get_donor(donor_id.strip())
        return self._page("donor_notifications",
                          {"donor_id": donor_id.strip() if donor_id else None,
                           "trigger": trigger},
                          "triggered_on, notification_id", co.DonorNotification,
                          limit=limit, offset=offset)

    def _children(self, table: str, record_type: type[ChildT], ids: list[str],
                  order: str) -> dict[str, list[ChildT]]:
        """Child rows grouped by notification, one query per table."""
        grouped: dict[str, list[ChildT]] = {identifier: [] for identifier in ids}
        if not ids:
            return grouped
        marks = ", ".join("?" for _ in ids)
        rows = self._query(f"SELECT * FROM {table} WHERE notification_id IN ({marks})"
                           f" ORDER BY {order}", tuple(ids))
        for row in rows:
            grouped[str(row["notification_id"])].append(from_row(record_type, row))
        return grouped

    def assessments(self, notifications: tuple[co.DonorNotification, ...], *,
                    as_of: date) -> tuple[co.NotificationAssessment, ...]:
        """Assess many notifications with three grouped child queries."""
        ids = [note.notification_id for note in notifications]
        attempts = self._children("notification_attempts", co.NotificationAttempt, ids,
                                  "attempted_at, attempt_id")
        sessions = self._children("counselling_sessions", co.CounsellingSession, ids,
                                  "held_at, session_id")
        tasks = self._children("partner_notification_tasks", co.PartnerNotificationTask,
                               ids, "due_on, task_id")
        return tuple(co.assess(note, tuple(attempts[note.notification_id]),
                               tuple(sessions[note.notification_id]),
                               tuple(tasks[note.notification_id]), as_of=as_of)
                     for note in notifications)

    def assessment(self, notification_id: str, *,
                   as_of: date | None = None) -> co.NotificationAssessment:
        note = self.get_notification(notification_id)
        return self.assessments((note,), as_of=as_of or utc_now().date())[0]

    def attempts_for(self, notification_id: str) -> tuple[co.NotificationAttempt, ...]:
        self.get_notification(notification_id)
        rows = self._children("notification_attempts", co.NotificationAttempt,
                              [notification_id.strip()], "attempted_at, attempt_id")
        return tuple(rows[notification_id.strip()])

    def sessions_for(self, notification_id: str) -> tuple[co.CounsellingSession, ...]:
        self.get_notification(notification_id)
        rows = self._children("counselling_sessions", co.CounsellingSession,
                              [notification_id.strip()], "held_at, session_id")
        return tuple(rows[notification_id.strip()])

    def partner_tasks_for(self, notification_id: str
                          ) -> tuple[co.PartnerNotificationTask, ...]:
        self.get_notification(notification_id)
        rows = self._children("partner_notification_tasks", co.PartnerNotificationTask,
                              [notification_id.strip()], "due_on, task_id")
        return tuple(rows[notification_id.strip()])
