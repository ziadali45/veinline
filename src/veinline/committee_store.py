"""Persistence for the hospital transfusion committee.

Meetings hang off a registered hospital; actions hang off the
quorate meeting that raised them and carry the hospital copied
from it, so a hospital summary never joins through a meeting that
moved. Every mutation is actor-attributed and audited in the same
transaction as the write.
"""

from __future__ import annotations

from dataclasses import replace

from veinline import committee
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
