"""Rare blood programme: the rare-donor registry.

The phenotype catalogue lives in ``veinline.rare_phenotypes``,
frozen units in ``veinline.rare_frozen``, thaw/wash checks in
``veinline.rare_thaw``, and international requests in
``veinline.rare_requests``; their public names are re-exported here
so existing ``veinline.rare_blood`` callers keep working.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from veinline import validation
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
from veinline.rare_requests import (
    FulfilmentAssessment,
    InternationalRareRequest,
    RequestStatus,
    RequestUrgency,
    assess_fulfilment,
    request_transition_refusal,
    validate_request,
)
from veinline.rare_thaw import (
    HAEMATOCRIT_BAND_PCT,
    HAEMOLYSIS_CEILING_PCT,
    PCT_BAND,
    RECOVERY_FLOOR_PCT,
    RESIDUAL_GLYCEROL_CEILING_PCT,
    ThawWashAssessment,
    ThawWashCheck,
    assess_thaw_wash,
    build_thaw_check,
    validate_thaw_check,
)
from veinline.records import Noted
from veinline.validation import RecordT

__all__ = [
    "FROZEN_SHELF_LIFE_YEARS", "HAEMATOCRIT_BAND_PCT", "HAEMOLYSIS_CEILING_PCT", "PCT_BAND",
    "RARE_ANTIGENS", "RARE_ANTIGEN_ORDER", "RARE_FREQUENCY_CEILING", "RARE_PHENOTYPES",
    "RECOVERY_FLOOR_PCT", "RESIDUAL_GLYCEROL_CEILING_PCT", "VOLUME_ML_BAND", "BloodGroup",
    "FrozenRareUnit", "FrozenUnitStatus", "FulfilmentAssessment", "GlycerolMethod",
    "InternationalRareRequest", "PhenotypeClaim", "RareDonorRegistration", "RarePhenotypeCode",
    "RarePhenotypeDefinition", "RareUnitEvent", "RareUnitEventKind", "RecordT",
    "RegistryStatus", "RequestStatus", "RequestUrgency", "ThawWashAssessment", "ThawWashCheck",
    "WashMethod", "assess_fulfilment", "assess_thaw_wash", "build_thaw_check",
    "definition_for", "derive_frozen_expiry", "extra_negative_count", "frequency_tier",
    "matches_antigen_profile", "normalise_rare_antigens", "request_transition_refusal",
    "require_definition_antigens", "validate_country_code", "validate_event",
    "validate_frozen_unit", "validate_registration", "validate_request", "validate_thaw_check",
]


class RegistryStatus(validation.ParseableEnum):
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
    return cleaned_rare_record(entry, donor_id=validation.require_identifier,
                               centre=validation.require_text,
                               country_code=validate_country_code(entry.country_code),
                               negative_antigens=negatives)
