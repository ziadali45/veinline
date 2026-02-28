"""Rare blood programme: registry, frozen stock, requests.

The phenotype catalogue and antigen-profile validation live in
``veinline.rare_phenotypes``; this module keeps the rare-donor
registry and re-exports the catalogue names callers already use
through ``veinline.rare_blood``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.blood import BloodGroup
from veinline.failures import reject
from veinline.rare_frozen import (
    FROZEN_SHELF_LIFE_YEARS,
    VOLUME_ML_BAND,
    FrozenRareUnit,
    FrozenUnitStatus,
    GlycerolMethod,
    RareUnitEvent,
    RareUnitEventKind,
    WashMethod,
    derive_frozen_expiry,
    validate_event,
    validate_frozen_unit,
)
from veinline.rare_phenotypes import (
    RARE_ANTIGEN_ORDER,
    RARE_ANTIGENS,
    RARE_FREQUENCY_CEILING,
    RARE_PHENOTYPES,
    PhenotypeClaim,
    RarePhenotypeCode,
    RarePhenotypeDefinition,
    cleaned_rare_record,
    definition_for,
    extra_negative_count,
    frequency_tier,
    matches_antigen_profile,
    normalise_rare_antigens,
    require_definition_antigens,
    validate_country_code,
)
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    require_exact_in_band,
    require_identifier,
    require_int_range,
    require_optional_identifier,
    require_text,
    transition_refusal,
)

__all__ = [
    "FROZEN_SHELF_LIFE_YEARS", "RARE_ANTIGENS", "RARE_ANTIGEN_ORDER", "RARE_FREQUENCY_CEILING",
    "RARE_PHENOTYPES", "VOLUME_ML_BAND", "BloodGroup", "FrozenRareUnit", "FrozenUnitStatus",
    "FulfilmentAssessment", "GlycerolMethod", "InternationalRareRequest", "PhenotypeClaim",
    "RareDonorRegistration", "RarePhenotypeCode", "RarePhenotypeDefinition", "RareUnitEvent",
    "RareUnitEventKind", "RegistryStatus", "RequestStatus", "RequestUrgency",
    "ThawWashAssessment", "ThawWashCheck", "WashMethod", "assess_fulfilment",
    "assess_thaw_wash", "build_thaw_check", "definition_for", "derive_frozen_expiry",
    "extra_negative_count", "frequency_tier", "matches_antigen_profile",
    "normalise_rare_antigens", "request_transition_refusal", "require_definition_antigens",
    "validate_country_code", "validate_event", "validate_frozen_unit", "validate_registration",
    "validate_request", "validate_thaw_check",
]

class RegistryStatus(ParseableEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True)
class RareDonorRegistration(PhenotypeClaim, Noted):
    """One donor on the rare registry, with contact consent state.

    Consent is explicit and split: ``consent_contact`` allows recall
    for a matching patient, ``consent_international`` additionally
    allows the (de-identified) profile to be shared with other
    countries' rare-donor panels. Withdrawal clears both.
    """

    donor_id: str  # registered donor on the registry
    phenotype_code: RarePhenotypeCode  # phenotype claimed
    negative_antigens: tuple[str, ...]
    country_code: str
    centre: str
    status: RegistryStatus
    consent_contact: bool
    consent_international: bool
    registered_on: date
    actor: str

    @property
    def contactable(self) -> bool:
        return self.status is RegistryStatus.ACTIVE and self.consent_contact



def validate_registration(entry: RareDonorRegistration, *,
                          today: date) -> RareDonorRegistration:
    """Normalise a registration, refusing unproven or unconsented claims."""
    negatives = require_definition_antigens(entry.phenotype_code,
                                            entry.negative_antigens)
    if entry.registered_on > today:
        reject(f"registered_on {entry.registered_on.isoformat()} is in the future",
               "future_registered_on")
    if entry.consent_international and not entry.consent_contact:
        reject("international sharing consent needs contact consent first",
               "international_without_contact_consent")
    if entry.status is RegistryStatus.ACTIVE and not entry.consent_contact:
        reject("an active registry entry needs contact consent",
               "active_without_contact_consent")
    if entry.status is RegistryStatus.WITHDRAWN and (
            entry.consent_contact or entry.consent_international):
        reject("a withdrawn registry entry cannot keep consent flags",
               "withdrawn_with_consent")
    return cleaned_rare_record(
        entry, donor_id=require_identifier, centre=require_text,
        country_code=validate_country_code(entry.country_code),
        negative_antigens=negatives)





# Thaw/wash release limits. Recovery is recovered red-cell volume
# over pre-freeze red-cell volume, exact: 182 of 210 mL is 260/3 %,
# and a float rounding that to 86.7 must never flip the 80% floor.
RECOVERY_FLOOR_PCT = Fraction(80)
HAEMOLYSIS_CEILING_PCT = Fraction(1)
HAEMATOCRIT_BAND_PCT = (Fraction(35), Fraction(65))
RESIDUAL_GLYCEROL_CEILING_PCT = Fraction(1)
PCT_BAND = (Fraction(0), Fraction(100))


@dataclass(frozen=True)
class ThawWashAssessment(Reasoned):
    """Quality verdict for one thaw/wash, with exact recovery."""

    recovery_pct: Fraction  # exact recovered share
    passed: bool  # every limit met
    expires_at: datetime


def assess_thaw_wash(*, wash_method: WashMethod, thawed_at: datetime,
                     pre_freeze_rbc_ml: int, recovered_rbc_ml: int,
                     haematocrit_pct: Fraction, haemolysis_pct: Fraction,
                     residual_glycerol_pct: Fraction) -> ThawWashAssessment:
    """Judge a deglycerolised unit; every limit is checked, none clamped.

    Recovering more red cells than were frozen is unusable input
    (a swapped volume), refused outright rather than passed at
    over 100%. Haemolysis must be strictly below 1%: exactly on
    the ceiling fails, as the ceiling is the limit itself.
    """
    require_aware(thawed_at)
    require_int_range(pre_freeze_rbc_ml, "pre_freeze_rbc_ml",
                      minimum=50, maximum=500)
    require_int_range(recovered_rbc_ml, "recovered_rbc_ml",
                      minimum=0, maximum=500)
    if recovered_rbc_ml > pre_freeze_rbc_ml:
        reject(f"recovered {recovered_rbc_ml} mL exceeds pre-freeze "
               f"{pre_freeze_rbc_ml} mL", "recovery_over_100")
    require_exact_in_band(haematocrit_pct, "haematocrit_pct", PCT_BAND)
    require_exact_in_band(haemolysis_pct, "haemolysis_pct", PCT_BAND)
    require_exact_in_band(residual_glycerol_pct, "residual_glycerol_pct", PCT_BAND)
    recovery = Fraction(recovered_rbc_ml, pre_freeze_rbc_ml) * 100
    reasons: list[str] = []
    if recovery < RECOVERY_FLOOR_PCT:
        reasons.append("recovery_below_80")
    if haemolysis_pct >= HAEMOLYSIS_CEILING_PCT:
        reasons.append("haemolysis_at_or_above_1")
    if not HAEMATOCRIT_BAND_PCT[0] <= haematocrit_pct <= HAEMATOCRIT_BAND_PCT[1]:
        reasons.append("haematocrit_outside_35_65")
    if residual_glycerol_pct > RESIDUAL_GLYCEROL_CEILING_PCT:
        reasons.append("residual_glycerol_above_1")
    return ThawWashAssessment(
        recovery_pct=recovery, passed=not reasons, reason_codes=tuple(reasons),
        expires_at=thawed_at + timedelta(hours=wash_method.post_thaw_hours))


@dataclass(frozen=True)
class ThawWashCheck(Reasoned, Noted):
    """One recorded thaw/wash quality check for a frozen unit."""

    check_id: str
    frozen_unit_id: str  # unit quality-checked
    checked_at: datetime
    wash_method: WashMethod
    pre_freeze_rbc_ml: int
    recovered_rbc_ml: int
    recovery_pct: Fraction  # stored exact recovery
    haematocrit_pct: Fraction
    haemolysis_pct: Fraction
    residual_glycerol_pct: Fraction
    passed: bool  # stored verdict, recomputed on validate
    expires_at: datetime
    actor: str


def _assess_check(check: ThawWashCheck) -> ThawWashAssessment:
    """Re-judge a check from its measured inputs, one spelling."""
    return assess_thaw_wash(
        wash_method=check.wash_method, thawed_at=check.checked_at,
        pre_freeze_rbc_ml=check.pre_freeze_rbc_ml,
        recovered_rbc_ml=check.recovered_rbc_ml,
        haematocrit_pct=check.haematocrit_pct,
        haemolysis_pct=check.haemolysis_pct,
        residual_glycerol_pct=check.residual_glycerol_pct)


def validate_thaw_check(check: ThawWashCheck) -> ThawWashCheck:
    """Normalise a check, refusing a verdict its numbers do not earn.

    The stored recovery, pass flag, reasons, and expiry are
    recomputed from the measured inputs, so a hand-written row or
    a caller bug cannot release a unit the assessment failed.
    """
    assessed = _assess_check(check)
    stored = (check.recovery_pct, check.passed, check.reason_codes, check.expires_at)
    earned = (assessed.recovery_pct, assessed.passed, assessed.reason_codes,
              assessed.expires_at)
    if stored != earned:
        reject("thaw check verdict does not match its measured inputs",
               "thaw_check_verdict_mismatch")
    return cleaned_rare_record(check, check_id=require_identifier,
                    frozen_unit_id=require_identifier)


def build_thaw_check(check_id: str, frozen_unit_id: str, *, wash_method: WashMethod,
                     thawed_at: datetime, pre_freeze_rbc_ml: int,
                     recovered_rbc_ml: int, haematocrit_pct: Fraction,
                     haemolysis_pct: Fraction, residual_glycerol_pct: Fraction,
                     actor: str, notes: str = "") -> ThawWashCheck:
    """Assess and package one thaw/wash check in a single step."""
    draft = ThawWashCheck(
        check_id=check_id, frozen_unit_id=frozen_unit_id, checked_at=thawed_at,
        wash_method=wash_method, pre_freeze_rbc_ml=pre_freeze_rbc_ml,
        recovered_rbc_ml=recovered_rbc_ml, recovery_pct=Fraction(0),
        haematocrit_pct=haematocrit_pct, haemolysis_pct=haemolysis_pct,
        residual_glycerol_pct=residual_glycerol_pct, passed=False,
        reason_codes=(), expires_at=thawed_at, actor=actor, notes=notes)
    assessed = _assess_check(draft)
    return validate_thaw_check(replace(
        draft, recovery_pct=assessed.recovery_pct, passed=assessed.passed,
        reason_codes=assessed.reason_codes, expires_at=assessed.expires_at))


class RequestUrgency(ParseableEnum):
    ROUTINE = "routine"
    URGENT = "urgent"
    EMERGENCY = "emergency"

    @property
    def target_hours(self) -> int:
        return {RequestUrgency.ROUTINE: 14 * 24, RequestUrgency.URGENT: 72,
                RequestUrgency.EMERGENCY: 24}[self]


class RequestStatus(ParseableEnum):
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
    return transition_refusal(current, target, _REQUEST_TRANSITIONS,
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
    require_int_range(request.units_needed, "units_needed", minimum=1, maximum=20)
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
    return cleaned_rare_record(
        request, request_id=require_identifier,
        requesting_centre=require_text, patient_ref=require_identifier,
        requesting_country=validate_country_code(
            request.requesting_country, "requesting_country"),
        required_antigens=required,
        matched_frozen_unit_id=require_optional_identifier(
            request.matched_frozen_unit_id, "matched_frozen_unit_id"),
        matched_donor_id=require_optional_identifier(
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
    require_int_range(frozen_available, "frozen_available", minimum=0,
                      maximum=100_000)
    require_int_range(active_donors, "active_donors", minimum=0, maximum=100_000)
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
