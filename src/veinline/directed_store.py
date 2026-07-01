"""Persistence for directed donation requests and donations.

Eligibility is derived from the donor record at recording time: a
permanent deferral, or a temporary deferral still running on the
donation date, refuses the directed donation exactly as it would an
allogeneic one. The assessment is recomputed live from stored rows,
so a request closed or a needed-by date passed changes the answer
without rewriting history. Every write audits in its transaction;
the audit detail never names a confidential exclusion.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

from veinline import directed as dd
from veinline.repository import Repository
from veinline.validation import validate_page


class DirectedStore(Repository):
    """Directed requests and donations over a shared store."""

    def open_request(self, request: dd.DirectedRequest, *, at: datetime,
                     actor: str) -> dd.DirectedRequest:
        with self._write(actor, at) as recorder:
            checked = dd.validate_request(replace(request, actor=recorder))
            self._require_new("directed_requests", checked.request_id,
                              "duplicate_directed_request")
            self._insert("directed_requests", checked)
            self._audit_event(
                recorder, "directed.request", checked.request_id,
                f"{checked.patient_ref} {checked.patient_group.value} "
                f"{checked.component_type.value} units {checked.units_requested} "
                f"needed by {checked.needed_by.isoformat()}")
        return checked

    def get_request(self, request_id: str) -> dd.DirectedRequest:
        return self._get("directed_requests", request_id.strip(),
                         "directed_request_not_found", dd.DirectedRequest)

    def list_requests(self, *, status: dd.RequestStatus | None = None,
                      limit: int = 100,
                      offset: int = 0) -> tuple[dd.DirectedRequest, ...]:
        validate_page(limit, offset)
        return self._page("directed_requests", {"status": status},
                          "needed_by, request_id", dd.DirectedRequest,
                          limit=limit, offset=offset)

    def donations(self, request_id: str) -> tuple[dd.DirectedDonation, ...]:
        self.get_request(request_id)
        return self._query_records(
            dd.DirectedDonation,
            "SELECT * FROM directed_donations WHERE request_id = ?"
            " ORDER BY donated_on, donation_id", (request_id.strip(),))

    def _donor_eligible(self, donor_id: str, on: date) -> bool:
        donor = self._store.get_donor(donor_id.strip())
        if donor.permanently_deferred:
            return False
        return donor.deferred_until is None or on >= donor.deferred_until

    def record(self, donation: dd.DirectedDonation, *, at: datetime,
               actor: str) -> dd.DonationAssessment:
        """Record one directed donation and answer its assessment."""
        with self._write(actor, at) as recorder:
            request = self.get_request(donation.request_id)
            self._require_new("directed_donations", donation.donation_id.strip(),
                              "duplicate_directed_donation")
            eligible = self._donor_eligible(donation.donor_id, donation.donated_on)
            judged = dd.assess_donation(request, donation, donor_eligible=eligible)
            stored = replace(donation, actor=recorder)
            self._insert("directed_donations", stored)
            self._audit_event(
                recorder, "directed.donation", stored.donation_id,
                f"request {request.request_id} donor {stored.donor_id} "
                f"{stored.relationship.value} accepted {judged.accepted} "
                f"irradiation required {judged.irradiation_required}")
        return judged

    def assessment(self, request_id: str) -> tuple[dd.DonationAssessment, ...]:
        """Every recorded donation judged live against its request."""
        request = self.get_request(request_id)
        return tuple(
            dd.assess_donation(
                request, donation,
                donor_eligible=self._donor_eligible(donation.donor_id,
                                                    donation.donated_on))
            for donation in self.donations(request_id))
