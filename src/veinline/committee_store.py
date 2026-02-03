"""Persistence for the hospital transfusion committee.

Meetings hang off a registered hospital; actions hang off the
quorate meeting that raised them and carry the hospital copied
from it, so a hospital summary never joins through a meeting that
moved. Every mutation is actor-attributed and audited in the same
transaction as the write.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from veinline import committee
from veinline.failures import block
from veinline.hospital_store import HospitalStore
from veinline.repository import Repository


class CommitteeStore(Repository):
    """Committee meetings, actions, and the governance summary."""

    def record_meeting(self, meeting: committee.CommitteeMeeting, *,
                       actor: str) -> committee.CommitteeMeeting:
        """Record one sitting with the KPI pack it reviewed."""
        checked = committee.validate_meeting(meeting)
        with self._write(actor) as recorder:
            HospitalStore(self._store).get_hospital(checked.hospital_id)
            self._require_new("committee_meetings", checked.meeting_id,
                              "duplicate_committee_meeting")
            self._insert("committee_meetings", replace(checked, actor=recorder))
            detail = (f"{checked.hospital_id} held {checked.held_on.isoformat()}; "
                      f"cadence {checked.cadence_months}m; attendees "
                      f"{checked.attendees}/{checked.quorum} quorum; agenda "
                      f"{checked.agenda_completeness}; wastage "
                      f"{checked.kpi.wastage_rate} ct {checked.kpi.ct_ratio} "
                      f"single-unit {checked.kpi.single_unit_rate}")
            if checked.kpi.breach_codes:
                detail += f"; {', '.join(checked.kpi.breach_codes)}"
            self._audit_event(recorder, "committee.meeting", checked.meeting_id, detail)
        return self.get_meeting(checked.meeting_id)

    def get_meeting(self, meeting_id: str) -> committee.CommitteeMeeting:
        return self._get("committee_meetings", meeting_id, "committee_meeting_not_found",
                         committee.CommitteeMeeting)

    def list_meetings(self, *, hospital_id: str | None = None, limit: int = 100,
                      offset: int = 0) -> tuple[committee.CommitteeMeeting, ...]:
        return self._page("committee_meetings", {"hospital_id": hospital_id},
                          "held_on, meeting_id", committee.CommitteeMeeting,
                          limit=limit, offset=offset)

    def add_action(self, action: committee.CommitteeAction, *,
                   actor: str) -> committee.CommitteeAction:
        """Raise an action from its meeting; the meeting must be quorate.

        The hospital is copied from the meeting, never trusted from
        the caller, and the action cannot open before the sitting
        that raised it.
        """
        checked = committee.validate_action(action)
        if not checked.is_open:
            block("a new committee action starts open", "committee_action_must_start_open")
        with self._write(actor) as recorder:
            meeting = self.get_meeting(checked.meeting_id)
            if not meeting.quorate:
                    block(f"meeting {meeting.meeting_id} was not quorate "
                      f"({meeting.attendees}/{meeting.quorum}); it raises no actions",
                      "committee_meeting_not_quorate")
            if checked.opened_on < meeting.held_on:
                    block("an action cannot open before its meeting sat",
                      "committee_action_before_meeting")
            self._require_new("committee_actions", checked.action_id,
                              "duplicate_committee_action")
            record = replace(checked, hospital_id=meeting.hospital_id, actor=recorder)
            self._insert("committee_actions", record)
            detail = (f"{meeting.hospital_id} from {meeting.meeting_id}; "
                      f"owner {checked.owner}; {checked.priority.value}; "
                      f"due {checked.due_on.isoformat()}; {checked.title}")
            self._audit_event(recorder, "committee.action", checked.action_id, detail)
        return self.get_action(checked.action_id)

    def get_action(self, action_id: str) -> committee.CommitteeAction:
        return self._get("committee_actions", action_id, "committee_action_not_found",
                         committee.CommitteeAction)

    def list_actions(self, *, hospital_id: str | None = None,
                     meeting_id: str | None = None, limit: int = 100,
                     offset: int = 0) -> tuple[committee.CommitteeAction, ...]:
        return self._page("committee_actions",
                          {"hospital_id": hospital_id, "meeting_id": meeting_id},
                          "due_on, action_id", committee.CommitteeAction,
                          limit=limit, offset=offset)

    def close_action(self, action_id: str, closed_on: date, closure_note: str, *,
                     actor: str) -> committee.CommitteeAction:
        """Close an open action with its evidence note; one-way."""
        with self._write(actor) as recorder:
            current = self.get_action(action_id.strip())
            if not current.is_open:
                block(f"action {current.action_id} is already closed",
                      "committee_action_already_closed")
            closed = committee.validate_action(replace(
                current, status=committee.ActionStatus.CLOSED, closed_on=closed_on,
                closure_note=closure_note))
            self._update("committee_actions", closed.action_id,
                         {"status": closed.status.value,
                          "closed_on": closed.closed_on.isoformat()
                          if closed.closed_on else None,
                          "closure_note": closed.closure_note})
            late = max(0, (closed_on - current.due_on).days)
            detail = (f"closed {closed_on.isoformat()}; {late} days late; "
                      f"{closed.closure_note}")
            self._audit_event(recorder, "committee.action_closed",
                              closed.action_id, detail)
        return self.get_action(closed.action_id)

    def summary(self, hospital_id: str, on: date) -> committee.CommitteeSummary:
        """Governance summary for one hospital as of a date."""
        HospitalStore(self._store).get_hospital(hospital_id.strip())
        meetings = self.list_meetings(hospital_id=hospital_id.strip(), limit=1000)
        actions = self.list_actions(hospital_id=hospital_id.strip(), limit=1000)
        return committee.summarise(hospital_id.strip(), meetings, actions, on)
