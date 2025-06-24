"""Persistence for donor notification and counselling.

Writes run their rule checks inside the same transaction as the
insert and its audit row, under a non-blank actor who becomes the
attribution. State, overdue-ness, and rates are derived on read from
attempts, sessions, and partner tasks, so they can never go stale.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import TypeVar

from veinline import counselling as co
from veinline.failures import block, reject
from veinline.records import from_row
from veinline.repository import Repository
from veinline.timeutil import utc_now
from veinline.validation import validate_page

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
    def get_partner_task(self, task_id: str) -> co.PartnerNotificationTask:
        return self._get("partner_notification_tasks", task_id.strip(),
                         "partner_task_not_found", co.PartnerNotificationTask)

    def create_partner_task(self, task: co.PartnerNotificationTask, *, actor: str,
                            today: date | None = None) -> co.PartnerNotificationTask:
        """Open a lookback partner task; confirmed positives only."""
        with self._write(actor) as creator:
            note = self.get_notification(task.notification_id)
            if not note.policy.partner_tasks_allowed:
                block(f"partner tasks follow a confirmed positive, not {note.trigger.value}",
                      "partner_tasks_not_allowed")
            stored = co.validate_partner_task(replace(task, notification_id=note.notification_id,
                                                      status=co.PartnerTaskStatus.PENDING,
                                                      resolved_on=None, resolved_by=""))
            if stored.created_on < note.triggered_on:
                reject("created_on precedes the trigger", "partner_task_before_trigger")
            if stored.created_on > (today or utc_now().date()):
                reject("created_on is in the future", "future_partner_task")
            state = self.assessment(note.notification_id, as_of=stored.created_on).state
            if state in (co.NotificationState.COMPLETE, co.NotificationState.DECLINED):
                block(f"{note.notification_id} is {state.value}", "notification_closed")
            self._require_new("partner_notification_tasks", stored.task_id,
                              "duplicate_partner_task")
            if any(t.partner_ref == stored.partner_ref
                   for t in self.partner_tasks_for(note.notification_id)):
                block(f"partner {stored.partner_ref} already tasked on {note.notification_id}",
                      "duplicate_partner_ref")
            self._insert("partner_notification_tasks", stored)
            self._audit_event(creator, "notification.partner_task", note.notification_id,
                              f"task {stored.task_id} partner {stored.partner_ref} "
                              f"due {stored.due_on.isoformat()}")
        return stored

    def resolve_partner_task(self, task_id: str, *, outcome: co.PartnerTaskStatus,
                             actor: str, resolved_on: date | None = None,
                             today: date | None = None) -> co.PartnerNotificationTask:
        """Close a pending partner task exactly once."""
        if outcome is co.PartnerTaskStatus.PENDING:
            reject("a partner task resolves to notified, declined, or unreachable",
                   "partner_resolution_pending")
        with self._write(actor) as resolver:
            current = self.get_partner_task(task_id)
            if current.is_resolved:
                block(f"partner task {current.task_id} already {current.status.value}",
                      "partner_task_resolved")
            resolved = co.validate_partner_task(replace(
                current, status=outcome, resolved_on=resolved_on or today or utc_now().date(),
                resolved_by=resolver))
            if (resolved.resolved_on is not None
                    and resolved.resolved_on > (today or utc_now().date())):
                reject("resolved_on is in the future", "future_partner_resolution")
            self._update("partner_notification_tasks", resolved.task_id,
                         {"status": outcome.value,
                          "resolved_on": resolved.resolved_on.isoformat()
                          if resolved.resolved_on else None,
                          "resolved_by": resolver})
            self._audit_event(resolver, "notification.partner_resolved",
                              resolved.notification_id,
                              f"task {resolved.task_id} {outcome.value}")
        return self.get_partner_task(task_id)

    def _all_assessments(self, as_of: date) -> tuple[co.NotificationAssessment, ...]:
        rows = self._query("SELECT * FROM donor_notifications"
                           " ORDER BY triggered_on, notification_id")
        notes = tuple(from_row(co.DonorNotification, row) for row in rows)
        return self.assessments(notes, as_of=as_of)

    def donor_summary(self, donor_id: str, *,
                      as_of: date | None = None) -> DonorNotificationSummary:
        """One donor's duties, states, and exact rates."""
        donor = self._store.get_donor(donor_id.strip())
        day = as_of or utc_now().date()
        notes = self.list_notifications(donor_id=donor.donor_id, limit=1000)
        items = self.assessments(notes, as_of=day)
        return DonorNotificationSummary(donor.donor_id, day, items, co.completion_rates(items))

    def overdue(self, *, as_of: date | None = None, limit: int = 100,
                offset: int = 0) -> tuple[co.NotificationAssessment, ...]:
        """Incomplete past deadline, most overdue first.

        A partner task past its own due date lists its notification
        even when the notification deadline itself has not passed.
        """
        validate_page(limit, offset)
        day = as_of or utc_now().date()
        flagged = [a for a in self._all_assessments(day) if a.is_overdue or a.partner_overdue]
        flagged.sort(key=lambda a: (-a.days_overdue, -a.partner_overdue,
                                    a.notification.due_on, a.notification.notification_id))
        return tuple(flagged[offset:offset + limit])

    def completion_summary(self, *, as_of: date | None = None) -> CompletionSummary:
        """Service-wide rates, overall and split by trigger."""
        day = as_of or utc_now().date()
        items = self._all_assessments(day)
        return CompletionSummary(day, co.completion_rates(items), co.rates_by_trigger(items))


@dataclass(frozen=True)
class DonorNotificationSummary:
    """One donor's notification picture, derived on read."""

    donor_id: str
    as_of: date
    assessments: tuple[co.NotificationAssessment, ...]
    rates: co.CompletionRates

    @property
    def incomplete(self) -> tuple[co.NotificationAssessment, ...]:
        return tuple(a for a in self.assessments if not a.complete
                     and a.state is not co.NotificationState.DECLINED)

    @property
    def overdue_count(self) -> int:
        return sum(1 for a in self.assessments if a.is_overdue or a.partner_overdue)


@dataclass(frozen=True)
class CompletionSummary:
    """Service-wide completion rates as of one date."""

    as_of: date
    rates: co.CompletionRates
    by_trigger: dict[co.NotificationTrigger, co.CompletionRates]

