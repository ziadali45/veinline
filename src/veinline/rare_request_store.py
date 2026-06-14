"""International rare-blood request persistence methods.

Split from veinline.rare_blood_store; RareBloodStore composes
this mixin, so callers see one store."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import TYPE_CHECKING, TypeVar

from veinline import rare_blood as rb
from veinline.failures import block
from veinline.repository import Repository
from veinline.timeutil import utc_now

RecordT = TypeVar("RecordT")

if TYPE_CHECKING:
    from veinline.blood import BloodGroup
    from veinline.rare_blood_store import RareDonorHit, RareSearchResult

class RareRequestMixin(Repository):
    """Methods split from RareBloodStore; composed by it."""

    def get_frozen_unit(self, frozen_unit_id: str) -> rb.FrozenRareUnit:
        raise NotImplementedError  # provided by RareBloodStore

    def get_registration(self, donor_id: str) -> rb.RareDonorRegistration:
        raise NotImplementedError  # provided by RareBloodStore

    def _list_page(self, table: str, filters: dict[str, object], order: str,
                   record: type[RecordT], *, limit: int,
                   offset: int) -> tuple[RecordT, ...]:
        raise NotImplementedError  # provided by RareBloodStore

    def search_profile(self, required_antigens: tuple[str, ...] = (), *,
                       phenotype_code: rb.RarePhenotypeCode | None = None,
                       patient_group: BloodGroup | None = None,
                       on: date | None = None, include_inactive: bool = False,
                       limit: int = 100, offset: int = 0) -> RareSearchResult:
        raise NotImplementedError  # provided by RareBloodStore

    @staticmethod
    def _group_ok(group: BloodGroup,
                  patient_group: BloodGroup | None) -> bool:
        raise NotImplementedError  # provided by RareBloodStore

    def _donor_hits(self, required: tuple[str, ...],
                    day: date) -> list[RareDonorHit]:
        raise NotImplementedError  # provided by RareBloodStore

    def create_request(self, request: rb.InternationalRareRequest, *,
                       actor: str) -> rb.InternationalRareRequest:
        """Record one international request in its submitted state."""
        with self._write(actor, at=request.requested_at) as recorder:
            created = rb.validate_request(replace(request, actor=recorder))
            if created.status is not rb.RequestStatus.SUBMITTED:
                block("a new international request starts submitted",
                      "request_must_start_submitted")
            self._require_new("international_rare_requests", created.request_id,
                              "duplicate_rare_request")
            self._insert("international_rare_requests", created)
            self._audit_event(recorder, "rare_request.submitted", created.request_id,
                f"{created.definition.label} {created.blood_group.value} "
                f"x{created.units_needed} for {created.requesting_country} "
                f"{created.urgency.value} needed by "
                f"{created.needed_by.isoformat()}")
        return created

    def get_request(self, request_id: str) -> rb.InternationalRareRequest:
        return self._get("international_rare_requests", request_id.strip(),
                         "rare_request_not_found", rb.InternationalRareRequest)

    def list_requests(self, *, status: rb.RequestStatus | None = None,
                      phenotype_code: rb.RarePhenotypeCode | None = None,
                      limit: int = 100,
                      offset: int = 0) -> tuple[rb.InternationalRareRequest, ...]:
        return self._list_page(
            "international_rare_requests",
            {"status": status, "phenotype_code": phenotype_code},
            "needed_by, request_id", rb.InternationalRareRequest, limit=limit, offset=offset)

    def request_assessment(self, request: rb.InternationalRareRequest, *,
                           on: date | None = None) -> rb.FulfilmentAssessment:
        """Local cover for a request from today's search results."""
        found = self.search_profile(
            request.required_antigens, phenotype_code=request.phenotype_code,
            patient_group=request.blood_group, on=on, limit=1000)
        return rb.assess_fulfilment(
            request, frozen_available=len(found.frozen_units),
            active_donors=len(found.donors))

    def advance_request(self, request_id: str, target: rb.RequestStatus, *,
                        actor: str, matched_frozen_unit_id: str | None = None,
                        matched_donor_id: str | None = None,
                        at: datetime | None = None) -> rb.InternationalRareRequest:
        """Move a request along its workflow, checking any new match.

        Matching a frozen unit reserves it against other open
        requests; shipping moves the unit itself to shipped in the
        same transaction, so stock and request never disagree.
        """
        moment = at or utc_now()
        with self._write(actor, at=moment) as mover:
            current = self.get_request(request_id)
            refusal = rb.request_transition_refusal(current.status, target)
            if refusal is not None:
                block(f"request {current.request_id} cannot move from "
                      f"{current.status.value} to {target.value}", refusal)
            moved = rb.validate_request(replace(
                current, status=target, actor=mover,
                matched_frozen_unit_id=(matched_frozen_unit_id
                                        or current.matched_frozen_unit_id),
                matched_donor_id=matched_donor_id or current.matched_donor_id))
            if matched_frozen_unit_id:
                self._check_unit_match(moved, matched_frozen_unit_id)
            if matched_donor_id:
                self._check_donor_match(moved, matched_donor_id, moment.date())
            if target is rb.RequestStatus.SHIPPED:
                self._ship_matched_unit(moved)
            self._update("international_rare_requests", moved.request_id, {
                "status": moved.status.value, "actor": mover,
                "matched_frozen_unit_id": moved.matched_frozen_unit_id,
                "matched_donor_id": moved.matched_donor_id})
            self._audit_event(mover, f"rare_request.{target.value}", moved.request_id,
                f"{current.status.value} -> {target.value} "
                f"unit {moved.matched_frozen_unit_id or '-'} "
                f"donor {moved.matched_donor_id or '-'}")
        return moved

    def _check_unit_match(self, request: rb.InternationalRareRequest,
                          frozen_unit_id: str) -> None:
        unit = self.get_frozen_unit(frozen_unit_id)
        if unit.status not in (rb.FrozenUnitStatus.FROZEN,
                               rb.FrozenUnitStatus.THAWED):
            block(f"unit {unit.frozen_unit_id} is {unit.status.value}",
                  "matched_unit_unavailable")
        if unit.phenotype_code is not request.phenotype_code or not \
                rb.matches_antigen_profile(unit.negative_antigens,
                                           request.required_antigens) or not \
                self._group_ok(unit.blood_group, request.blood_group):
            block(f"unit {unit.frozen_unit_id} does not match the request",
                  "matched_unit_mismatch")
        clash = self._exists(
            "SELECT 1 FROM international_rare_requests"
            " WHERE matched_frozen_unit_id = ? AND request_id != ?"
            " AND status IN ('matched', 'shipped')",
            (unit.frozen_unit_id, request.request_id))
        if clash:
            block(f"unit {unit.frozen_unit_id} is matched to another request",
                  "frozen_unit_already_matched")

    def _check_donor_match(self, request: rb.InternationalRareRequest,
                           donor_id: str, on: date) -> None:
        hits = [hit for hit in self._donor_hits(request.required_antigens, on)
                if hit.registration.donor_id == donor_id.strip()]
        if not hits or not hits[0].active or \
                hits[0].registration.phenotype_code is not request.phenotype_code or \
                not self._group_ok(hits[0].blood_group, request.blood_group):
            block(f"donor {donor_id} cannot cover this request",
                  "matched_donor_mismatch")

    def _ship_matched_unit(self, request: rb.InternationalRareRequest) -> None:
        # validate_request already refused a shipped request with no unit.
        unit = self.get_frozen_unit(request.matched_frozen_unit_id or "")
        if unit.status not in (rb.FrozenUnitStatus.FROZEN,
                               rb.FrozenUnitStatus.THAWED):
            block(f"unit {unit.frozen_unit_id} is {unit.status.value}",
                  "matched_unit_unavailable")
        self._update("frozen_rare_units", unit.frozen_unit_id,
                     {"status": rb.FrozenUnitStatus.SHIPPED.value})
