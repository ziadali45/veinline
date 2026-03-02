"""International rare-blood requests and fulfilment cover.

A request is searched, matched to a frozen unit or registry donor,
shipped, then fulfilled; cancellation and unfulfilled close it from
the early states only, so a shipped unit can never quietly un-ship
in the record. Cover is judged frozen stock first, donor recall
second, international escalation last.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline import validation
from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.rare_phenotypes import (
    PhenotypeClaim,
    RarePhenotypeCode,
    cleaned_rare_record,
    require_definition_antigens,
    validate_country_code,
)
from veinline.records import Noted
from veinline.timeutil import require_aware


class RequestUrgency(validation.ParseableEnum):
    ROUTINE = "routine"
    URGENT = "urgent"
    EMERGENCY = "emergency"

    @property
    def target_hours(self) -> int:
        return {RequestUrgency.ROUTINE: 14 * 24, RequestUrgency.URGENT: 72,
                RequestUrgency.EMERGENCY: 24}[self]


class RequestStatus(validation.ParseableEnum):
    SUBMITTED = "submitted"
    SEARCHING = "searching"
    MATCHED = "matched"
    SHIPPED = "shipped"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"
    UNFULFILLED = "unfulfilled"

    @property
    def is_open(self) -> bool:
        return self in (RequestStatus.SUBMITTED, RequestStatus.SEARCHING,
                        RequestStatus.MATCHED, RequestStatus.SHIPPED)


# A request is searched, matched to a unit or donor, shipped, then
# fulfilled; cancellation/unfulfilled close it from the early states
# only, so a shipped unit can never quietly un-ship in the record.
_REQUEST_TRANSITIONS: dict[RequestStatus, frozenset[RequestStatus]] = {
    RequestStatus.SUBMITTED: frozenset({RequestStatus.SEARCHING,
                                        RequestStatus.CANCELLED,
                                        RequestStatus.UNFULFILLED}),
    RequestStatus.SEARCHING: frozenset({RequestStatus.MATCHED,
                                        RequestStatus.CANCELLED,
                                        RequestStatus.UNFULFILLED}),
    RequestStatus.MATCHED: frozenset({RequestStatus.SHIPPED,
                                      RequestStatus.CANCELLED}),
    RequestStatus.SHIPPED: frozenset({RequestStatus.FULFILLED}),
    RequestStatus.FULFILLED: frozenset(),
    RequestStatus.CANCELLED: frozenset(),
    RequestStatus.UNFULFILLED: frozenset(),
}


def request_transition_refusal(current: RequestStatus,
                               target: RequestStatus) -> str | None:
    """Stable refusal code for a status move, or None when allowed."""
    return validation.transition_refusal(current, target, _REQUEST_TRANSITIONS,
                              entity="rare_request")


@dataclass(frozen=True)
class InternationalRareRequest(PhenotypeClaim, Noted):
    """One cross-border request for rare units.

    ``patient_ref`` is the requesting centre's opaque reference,
    never a name. ``matched_frozen_unit_id``/``matched_donor_id``
    record the primary match provenance; multi-unit cover is
    judged by the fulfilment assessment, not by one identifier.
    """

    request_id: str
    phenotype_code: RarePhenotypeCode  # phenotype requested
    required_antigens: tuple[str, ...]  # patient needs these negative
    blood_group: BloodGroup  # patient group
    units_needed: int  # units the centre asked for
    requesting_country: str
    requesting_centre: str
    patient_ref: str
    urgency: RequestUrgency
    status: RequestStatus
    requested_at: datetime
    needed_by: datetime
    matched_frozen_unit_id: str | None
    matched_donor_id: str | None
    actor: str

    def lead_time_hours(self, at: datetime) -> Fraction:
        """Exact hours from ``at`` to the deadline; negative is overdue."""
        require_aware(at)
        seconds = (self.needed_by - at).total_seconds()
        return Fraction(int(seconds), 3600)

    def within_target(self) -> bool:
        """Deadline inside the urgency target from the request moment."""
        return self.lead_time_hours(self.requested_at) <= self.urgency.target_hours


def validate_request(request: InternationalRareRequest) -> InternationalRareRequest:
    """Normalise a request, refusing impossible deadlines or matches."""
    require_aware(request.requested_at)
    require_aware(request.needed_by)
    required = require_definition_antigens(request.phenotype_code,
                                           request.required_antigens)
    validation.require_int_range(request.units_needed, "units_needed", minimum=1, maximum=20)
    if request.needed_by <= request.requested_at:
        reject("needed_by must be after the request moment", "needed_by_not_future")
    if request.status in (RequestStatus.MATCHED, RequestStatus.SHIPPED,
                          RequestStatus.FULFILLED) and not (
            request.matched_frozen_unit_id or request.matched_donor_id):
        reject(f"a {request.status.value} request needs a matched unit or donor",
               "matched_without_match")
    if request.status in (RequestStatus.SHIPPED, RequestStatus.FULFILLED) and (
            not request.matched_frozen_unit_id):
        reject(f"a {request.status.value} request needs a shipped frozen unit",
               "shipped_without_unit")
    return cleaned_rare_record(request, request_id=validation.require_identifier,
                               requesting_centre=validation.require_text,
                               patient_ref=validation.require_identifier,
                               requesting_country=validate_country_code(
                                   request.requesting_country, "requesting_country"),
                               required_antigens=required,
                               matched_frozen_unit_id=validation.require_optional_identifier(
                                   request.matched_frozen_unit_id, "matched_frozen_unit_id"),
                               matched_donor_id=validation.require_optional_identifier(
                                   request.matched_donor_id, "matched_donor_id"))


@dataclass(frozen=True)
class FulfilmentAssessment:
    """Can local frozen stock and registry donors cover a request?

    Each active registry donor is counted as one recallable unit;
    that assumption is stated here because a donor who gave last
    month may not be recallable, which the search's activity and
    deferral checks already narrow before this count is taken.
    """

    units_needed: int  # cover target
    frozen_available: int
    active_donors: int  # recallable registry donors
    frozen_cover: int
    donor_cover: int
    shortfall: int
    recommendation: str

    @property
    def can_fulfil_locally(self) -> bool:
        return self.shortfall == 0


def assess_fulfilment(request: InternationalRareRequest, *, frozen_available: int,
                      active_donors: int) -> FulfilmentAssessment:
    """Cover order: frozen stock first, donor recall, then escalation."""
    validation.require_int_range(frozen_available, "frozen_available", minimum=0,
                      maximum=100_000)
    validation.require_int_range(active_donors, "active_donors", minimum=0, maximum=100_000)
    frozen_cover = min(request.units_needed, frozen_available)
    donor_cover = min(request.units_needed - frozen_cover, active_donors)
    shortfall = request.units_needed - frozen_cover - donor_cover
    if frozen_cover == request.units_needed:
        recommendation = "frozen_stock"
    elif shortfall == 0:
        recommendation = "donor_recall"
    else:
        recommendation = "international_escalation"
    return FulfilmentAssessment(
        units_needed=request.units_needed, frozen_available=frozen_available,
        active_donors=active_donors, frozen_cover=frozen_cover,
        donor_cover=donor_cover, shortfall=shortfall,
        recommendation=recommendation)
