"""Persistence for donor notification and counselling.

Writes run their rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor who becomes the
attribution. State, overdue-ness, and rates are derived on read from
attempts, sessions, and partner tasks, so they can never go stale.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import TypeVar

from veinline import counselling as co
from veinline.failures import block, reject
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
    def record_attempt(self, attempt: co.NotificationAttempt, *, actor: str,
                       now: datetime | None = None) -> co.NotificationAttempt:
        """Record one try, enforcing limit, spacing, and escalation.

        Five attempts is the ceiling, retries wait their exact delay,
        a registered letter is an escalation (three tries first), and
        a channel that bounced as invalid is never retried as-is.
        """
        with self._write(actor) as attempter:
            note = self.get_notification(attempt.notification_id)
            stored = co.validate_attempt(replace(attempt, attempted_by=attempter,
                                                 notification_id=note.notification_id))
            moment = now or utc_now()
            if stored.attempted_at.date() < note.triggered_on:
                reject("attempted_at precedes the trigger", "attempt_before_trigger")
            if stored.attempted_at > moment:
                reject("attempted_at is in the future", "future_attempt")
            self._require_new("notification_attempts", stored.attempt_id, "duplicate_attempt")
            prior = self.attempts_for(note.notification_id)
            self._guard_attempt(note, prior, stored)
            self._insert("notification_attempts", stored)
            after = co.escalation_for(note, (*prior, stored))
            self._audit_event(attempter, "notification.attempt", note.notification_id,
                              f"{stored.channel.value} {stored.outcome.value} "
                              f"attempt {after.attempts_made}/{co.MAX_ATTEMPTS} "
                              f"next {after.next_action}")
        return stored

    @staticmethod
    def _guard_attempt(note: co.DonorNotification,
                       prior: tuple[co.NotificationAttempt, ...],
                       stored: co.NotificationAttempt) -> None:
        if co.notified_at(prior, note.trigger) is not None:
            block(f"{note.notification_id} donor already notified", "already_notified")
        if any(a.outcome is co.AttemptOutcome.DECLINED for a in prior):
            block(f"{note.notification_id} donor declined contact", "notification_declined")
        if len(prior) >= co.MAX_ATTEMPTS:
            block(f"{note.notification_id} attempts exhausted at {co.MAX_ATTEMPTS}",
                  "attempts_exhausted")
        if prior and stored.attempted_at < prior[-1].attempted_at:
            reject("attempted_at precedes the previous attempt", "attempt_out_of_order")
        escalation = co.escalation_for(note, prior)
        if (escalation.next_attempt_on is not None
                and stored.attempted_at.date() < escalation.next_attempt_on):
            block(f"next attempt not due until {escalation.next_attempt_on.isoformat()}",
                  "attempt_too_soon")
        if (stored.channel is co.ContactChannel.REGISTERED_LETTER
                and len(prior) < co.REGISTERED_LETTER_AFTER_ATTEMPTS):
            block("a registered letter escalates after three attempts",
                  "registered_letter_too_early")
        if (prior and prior[-1].outcome is co.AttemptOutcome.INVALID_CONTACT
                and stored.channel is prior[-1].channel):
            block(f"{stored.channel.value} already bounced as invalid",
                  "invalid_channel_reused")

    def record_session(self, session: co.CounsellingSession, *, actor: str,
                       now: datetime | None = None) -> co.CounsellingSession:
        """Record counselling held after the donor was told.

        A partial session is stored as partial; only a session that
        completes the checklist closes the duty, and after that no
        second completing session may rewrite the record.
        """
        with self._write(actor) as counsellor:
            note = self.get_notification(session.notification_id)
            stored = co.validate_session(replace(session, counsellor=counsellor,
                                                 notification_id=note.notification_id))
            if stored.held_at > (now or utc_now()):
                reject("held_at is in the future", "future_session")
            self._require_new("counselling_sessions", stored.session_id, "duplicate_session")
            told_at = co.notified_at(self.attempts_for(note.notification_id), note.trigger)
            if told_at is None or stored.held_at < told_at:
                block("counselling cannot precede the donor being told",
                      "counselling_before_notification")
            if any(co.session_completes(s, note.trigger)
                   for s in self.sessions_for(note.notification_id)):
                block(f"{note.notification_id} counselling already complete",
                      "counselling_already_complete")
            self._insert("counselling_sessions", stored)
            missing = co.missing_topics(stored, note.trigger)
            detail = ("complete" if co.session_completes(stored, note.trigger)
                      else f"incomplete missing {','.join(missing) or 'understanding/referral'}")
            self._audit_event(counsellor, "notification.counselling", note.notification_id,
                              f"session {stored.session_id} {detail}")
        return stored
