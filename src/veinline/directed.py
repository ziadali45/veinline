"""Directed donations: a named donor gives for a named patient.

Directed donation is offered reluctantly and recorded strictly. The
donor must meet every allogeneic criterion -- a family member who
would be deferred for a stranger is deferred for their relative too,
because the infection risk travels with the unit, not the intention.
Two risks are specific to directed units. First, transfusion-
associated graft-versus-host disease: a related donor may share HLA
haplotypes with the patient, so every directed cellular component is
irradiated, no exceptions for "just a cousin". Second, coercion: the
donor interview is private and a confidential unit exclusion option
is always offered, so a donor who cannot safely say no in front of
family can still keep their unit out of the patient. A directed unit
is reserved for its patient until expiry and is never released to
general inventory; if it is not transfused it is discarded, because
releasing it would break the promise it was collected under.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta

from veinline.blood import BloodGroup, ComponentType, compatible
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.validation import ParseableEnum, cleaned_record, require_identifier

# Cellular components carry viable lymphocytes; plasma and
# cryoprecipitate do not need irradiation for TA-GVHD prevention.
CELLULAR = frozenset({ComponentType.WHOLE_BLOOD, ComponentType.RED_CELLS,
                      ComponentType.PLATELETS})
# A directed unit is held for its patient this long past the planned
# transfusion date before the reserve is reviewed for discard; it is
# never silently released.
RESERVE_REVIEW_DAYS = 7
MAX_UNITS_PER_REQUEST = 6


class Relationship(ParseableEnum):
    PARENT = "parent"
    SIBLING = "sibling"
    CHILD = "child"
    SPOUSE = "spouse"
    FRIEND = "friend"
    COMMUNITY = "community"

    @property
    def is_blood_relative(self) -> bool:
        return self in {Relationship.PARENT, Relationship.SIBLING,
                        Relationship.CHILD}


class RequestStatus(ParseableEnum):
    OPEN = "open"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


@dataclass(frozen=True)
class DirectedRequest(Noted):
    """One patient's directed-donation request and its terms."""

    request_id: str
    patient_ref: str
    patient_group: BloodGroup
    component_type: ComponentType
    units_requested: int
    needed_by: date
    requested_on: date
    status: RequestStatus = RequestStatus.OPEN
    actor: str = ""


def validate_request(request: DirectedRequest) -> DirectedRequest:
    if not 1 <= request.units_requested <= MAX_UNITS_PER_REQUEST:
        reject(f"units_requested {request.units_requested} outside "
               f"1..{MAX_UNITS_PER_REQUEST}", "directed_units_out_of_range")
    if request.needed_by < request.requested_on:
        reject("needed_by precedes the request", "directed_needed_before_request")
    return cleaned_record(request, request_id=require_identifier,
                          patient_ref=require_identifier)


@dataclass(frozen=True)
class DirectedDonation(Noted):
    """One directed donation, judged before it is collected."""

    donation_id: str
    request_id: str
    donor_id: str
    donor_group: BloodGroup
    relationship: Relationship
    donated_on: date
    confidential_exclusion: bool = False
    irradiated: bool = False
    actor: str = ""


@dataclass(frozen=True)
class DonationAssessment(Reasoned):
    """Whether a directed donation may proceed, and on what terms."""

    accepted: bool
    irradiation_required: bool
    usable_for_patient: bool


def assess_donation(request: DirectedRequest, donation: DirectedDonation, *,
                    donor_eligible: bool) -> DonationAssessment:
    """Judge one directed donation against its request.

    Eligibility is the allogeneic verdict, passed in: directed status
    never overrides a deferral. Incompatibility and confidential
    exclusion make the unit unusable for the patient; both are
    recorded, neither is announced to the family.
    """
    checked = validate_request(request)
    reasons: list[str] = []
    if checked.status is not RequestStatus.OPEN:
        reasons.append("request_not_open")
    if not donor_eligible:
        reasons.append("donor_not_eligible")
    if donation.donated_on > checked.needed_by:
        reasons.append("donated_after_needed_by")
    irradiation = checked.component_type in CELLULAR
    compatible_unit = compatible(donation.donor_group, checked.patient_group,
                                 checked.component_type)
    if not compatible_unit:
        reasons.append("donor_group_incompatible")
    if donation.confidential_exclusion:
        reasons.append("confidential_unit_exclusion")
    accepted = not reasons
    return DonationAssessment(
        accepted=accepted, irradiation_required=irradiation,
        usable_for_patient=accepted, reason_codes=tuple(reasons))


def require_irradiated(request: DirectedRequest,
                       donation: DirectedDonation) -> DirectedDonation:
    """Refuse an unirradiated directed cellular unit at issue."""
    if request.component_type in CELLULAR and not donation.irradiated:
        reject("directed cellular components must be irradiated "
               "(TA-GVHD prevention)", "directed_irradiation_required")
    return donation


def reserve_review_on(request: DirectedRequest) -> date:
    """When an unused directed reserve is reviewed for discard."""
    return request.needed_by + timedelta(days=RESERVE_REVIEW_DAYS)


def close_request(request: DirectedRequest, *, units_transfused: int,
                  on: date) -> DirectedRequest:
    """Close a request fulfilled, expired, or still open, exactly."""
    checked = validate_request(request)
    if units_transfused >= checked.units_requested:
        return replace(checked, status=RequestStatus.FULFILLED)
    if on > reserve_review_on(checked):
        return replace(checked, status=RequestStatus.EXPIRED)
    return checked
