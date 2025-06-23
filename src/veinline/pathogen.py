"""Pathogen reduction technology (PRT) for blood components.

Three established approaches are modelled as service protocols: a
photosensitiser plus light inactivates nucleic-acid-bearing
pathogens in the component before issue. Amotosalen with UVA and
riboflavin with UV suit platelets and plasma (riboflavin also whole
blood); methylene blue with visible light is a plasma-only method.
Red cells and cryoprecipitate have no protocol here and are refused,
never silently treated under another component's rules.

The protocol table is service policy, stated once: agent
concentration, light energy dose, the component volume band the
illumination geometry is validated for, the illumination time band,
and the post-treatment expiry cap. Numbers are exact: concentrations
and doses are ``Fraction`` values, so the agent dose in a unit
(concentration x volume) and every derived percentage below are
arithmetic, not float approximations. Treatment never extends
expiry, matching the processing rule in ``veinline.components``: a
cap can only bring the expiry derived at collection earlier.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.components import ComponentStatus, ComponentUnit
from veinline.failures import block, reject
from veinline.lab_qc import parse_qc_decimal
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, parse_enum, require_identifier, require_text

# Platelet shelf life is short, so a treated platelet unit is capped
# days after treatment rather than trusting the collection expiry;
# methylene-blue plasma and riboflavin whole blood must move on to
# freezing or component preparation within a day. Amotosalen and
# riboflavin plasma are frozen after treatment, so their collection
# expiry stands (cap None).
PLATELET_CAP_HOURS = 120
RIBOFLAVIN_PLATELET_CAP_HOURS = 168
NEXT_STEP_CAP_HOURS = 24


class PrtMethod(ParseableEnum):
    AMOTOSALEN_UVA = "amotosalen_uva"
    RIBOFLAVIN_UV = "riboflavin_uv"
    METHYLENE_BLUE = "methylene_blue"

    @classmethod
    def parse(cls, text: str) -> PrtMethod:
        return parse_enum(cls, text, field="method")


@dataclass(frozen=True)
class PrtProtocol:
    """One method applied to one component type, as service policy."""

    method: PrtMethod
    component_type: ComponentType
    agent: str
    concentration_umol_per_l: Fraction
    energy_dose: Fraction
    energy_unit: str
    volume_min_ml: int
    volume_max_ml: int
    illumination_min_minutes: Fraction
    illumination_max_minutes: Fraction
    expiry_cap_hours: int | None

    def dose_umol(self, volume_ml: int) -> Fraction:
        """Exact agent amount in the bag: concentration x volume."""
        return self.concentration_umol_per_l * volume_ml / 1000

    def volume_in_range(self, volume_ml: int) -> bool:
        return self.volume_min_ml <= volume_ml <= self.volume_max_ml


# (method, agent, concentration umol/L, energy dose, energy unit)
_AgentSpec = tuple[PrtMethod, str, int, Fraction, str]


def _protocol(spec: _AgentSpec, component: ComponentType, *, volumes: tuple[int, int],
              illumination: tuple[int, int], cap_hours: int | None) -> PrtProtocol:
    method, agent, concentration, energy, energy_unit = spec
    return PrtProtocol(method, component, agent, Fraction(concentration), energy, energy_unit,
                       volumes[0], volumes[1], Fraction(illumination[0]),
                       Fraction(illumination[1]), cap_hours)


_AMOTOSALEN = (PrtMethod.AMOTOSALEN_UVA, "amotosalen", 150, Fraction(3), "J/cm2")
_RIBOFLAVIN = (PrtMethod.RIBOFLAVIN_UV, "riboflavin", 50, Fraction(156, 25), "J/mL")
_METHYLENE_BLUE = (PrtMethod.METHYLENE_BLUE, "methylene_blue", 1, Fraction(180), "J/cm2")

PROTOCOLS: dict[tuple[PrtMethod, ComponentType], PrtProtocol] = {
    (spec[0], component): _protocol(spec, component, volumes=volumes,
                                    illumination=illumination, cap_hours=cap)
    for spec, component, volumes, illumination, cap in (
        (_AMOTOSALEN, ComponentType.PLATELETS, (255, 325), (3, 6), PLATELET_CAP_HOURS),
        (_AMOTOSALEN, ComponentType.PLASMA, (385, 650), (6, 10), None),
        (_RIBOFLAVIN, ComponentType.PLATELETS, (170, 360), (5, 15),
         RIBOFLAVIN_PLATELET_CAP_HOURS),
        (_RIBOFLAVIN, ComponentType.PLASMA, (170, 360), (5, 15), None),
        (_RIBOFLAVIN, ComponentType.WHOLE_BLOOD, (350, 500), (10, 20), NEXT_STEP_CAP_HOURS),
        (_METHYLENE_BLUE, ComponentType.PLASMA, (235, 315), (15, 30), NEXT_STEP_CAP_HOURS),
    )
}


def protocol_for(method: PrtMethod, component_type: ComponentType) -> PrtProtocol | None:
    return PROTOCOLS.get((method, component_type))


def applicable_methods(component_type: ComponentType) -> tuple[PrtMethod, ...]:
    """Methods with a protocol for this component, in method order."""
    return tuple(method for method in PrtMethod if protocol_for(method, component_type))


def require_protocol(method: PrtMethod, component_type: ComponentType) -> PrtProtocol:
    protocol = protocol_for(method, component_type)
    if protocol is None:
        block(f"{method.value} has no protocol for {component_type.value}",
              "method_not_applicable")
    return protocol


def parse_exact_fraction(text: str, field: str) -> Fraction:
    """Operator decimal text as an exact fraction, never a float."""
    return Fraction(parse_qc_decimal(text, field))


def capped_expiry(unit: ComponentUnit, method: PrtMethod, treated_at: datetime) -> datetime:
    """Expiry after treatment: the protocol cap, never an extension."""
    require_aware(treated_at)
    protocol = require_protocol(method, unit.component_type)
    if protocol.expiry_cap_hours is None:
        return unit.expires_at
    return min(unit.expires_at, treated_at + timedelta(hours=protocol.expiry_cap_hours))


def _unit_state_reasons(unit: ComponentUnit, at: datetime, status_code: str) -> list[str]:
    """Status and expiry reasons shared by treatment and release."""
    reasons = []
    if unit.status not in (ComponentStatus.QUARANTINED, ComponentStatus.AVAILABLE):
        reasons.append(status_code)
    if at >= unit.expires_at:
        reasons.append("component_expired")
    return reasons


@dataclass(frozen=True)
class TreatmentAssessment:
    """Whether a unit may be treated now, with every reason it may not."""

    unit_id: str
    method: PrtMethod
    eligible: bool
    reason_codes: tuple[str, ...]


def assess_treatment(unit: ComponentUnit, method: PrtMethod, volume_ml: int,
                     at: datetime) -> TreatmentAssessment:
    """Judge treatment eligibility without recording anything.

    Reasons accumulate rather than stopping at the first, so an
    operator fixing one problem sees the rest in the same answer.
    """
    require_aware(at)
    reasons: list[str] = []
    protocol = protocol_for(method, unit.component_type)
    if protocol is None:
        reasons.append("method_not_applicable")
    elif not protocol.volume_in_range(volume_ml):
        reasons.append("volume_out_of_range")
    if volume_ml != unit.volume_ml:
        reasons.append("volume_mismatch")
    reasons.extend(_unit_state_reasons(unit, at, "unit_not_treatable"))
    if at < unit.created_at:
        reasons.append("processing_before_creation")
    if unit.frozen_at is not None and unit.thawed_at is None:
        reasons.append("unit_frozen")
    return TreatmentAssessment(unit.unit_id, method, not reasons, tuple(reasons))


@dataclass(frozen=True)
class PathogenTreatment:
    """One PRT treatment of one unit, mirroring its stored row."""

    treatment_id: str
    unit_id: str
    method: PrtMethod
    component_type: ComponentType
    volume_ml: int
    dose_umol: Fraction
    energy_dose: Fraction
    energy_unit: str
    illumination_minutes: Fraction
    treated_at: datetime
    treated_by: str
    expiry_before: datetime
    expiry_after: datetime
    notes: str = ""


def build_treatment(treatment_id: str, unit: ComponentUnit, method: PrtMethod, *,
                    volume_ml: int, illumination_minutes: Fraction, treated_at: datetime,
                    treated_by: str, notes: str = "") -> PathogenTreatment:
    """A treatment record with dose, energy, and expiry derived exactly."""
    assessment = assess_treatment(unit, method, volume_ml, treated_at)
    if not assessment.eligible:
        code = assessment.reason_codes[0]
        block(f"{unit.unit_id} cannot be treated: {', '.join(assessment.reason_codes)}", code)
    protocol = require_protocol(method, unit.component_type)
    treatment = PathogenTreatment(
        treatment_id, unit.unit_id, method, unit.component_type, volume_ml,
        protocol.dose_umol(volume_ml), protocol.energy_dose, protocol.energy_unit,
        illumination_minutes, treated_at, treated_by, unit.expires_at,
        capped_expiry(unit, method, treated_at), notes)
    return validate_treatment(treatment, unit)


def validate_treatment(treatment: PathogenTreatment, unit: ComponentUnit) -> PathogenTreatment:
    """Check a record against its unit and protocol; return it cleaned.

    Dose, energy, and the expiry adjustment are derived values: a
    record claiming different ones is refused rather than stored,
    so the stored row can never disagree with the protocol table.
    """
    if treatment.unit_id != unit.unit_id or treatment.component_type is not unit.component_type:
        reject("treatment does not describe this unit", "treatment_unit_mismatch")
    protocol = require_protocol(treatment.method, unit.component_type)
    if not protocol.volume_in_range(treatment.volume_ml):
        reject(f"volume {treatment.volume_ml}ml outside the {treatment.method.value} band "
               f"{protocol.volume_min_ml}..{protocol.volume_max_ml}ml", "volume_out_of_range")
    if treatment.dose_umol != protocol.dose_umol(treatment.volume_ml):
        reject("dose does not match concentration x volume", "dose_mismatch")
    if (treatment.energy_dose, treatment.energy_unit) != (protocol.energy_dose,
                                                           protocol.energy_unit):
        reject("energy dose does not match the protocol", "energy_dose_mismatch")
    if not protocol.illumination_min_minutes <= treatment.illumination_minutes \
            <= protocol.illumination_max_minutes:
        reject(f"illumination {treatment.illumination_minutes} minutes outside "
               f"{protocol.illumination_min_minutes}..{protocol.illumination_max_minutes}",
               "illumination_out_of_range")
    require_aware(treatment.treated_at)
    if treatment.expiry_before != unit.expires_at:
        reject("expiry_before is not the unit expiry", "expiry_mismatch")
    if treatment.expiry_after != capped_expiry(unit, treatment.method, treatment.treated_at):
        reject("expiry_after is not the capped expiry", "expiry_mismatch")
    return replace(treatment, treatment_id=require_identifier(treatment.treatment_id,
                                                              "treatment_id"),
                   treated_by=require_text(treatment.treated_by, "treated_by"),
                   notes=treatment.notes.strip())


class PathogenClass(ParseableEnum):
    ENVELOPED_VIRUS = "enveloped_virus"
    NON_ENVELOPED_VIRUS = "non_enveloped_virus"
    GRAM_POSITIVE_BACTERIA = "gram_positive_bacteria"
    GRAM_NEGATIVE_BACTERIA = "gram_negative_bacteria"
    PARASITE = "parasite"
    BACTERIAL_SPORE = "bacterial_spore"


# Log10 reduction by method and pathogen class, as service policy.
# Whole logs only, rounded down: the survival fraction 10^-reduction
# is then an exact Fraction and the table never claims a partial log
# the validation did not earn. The pattern is the known PRT shape --
# enveloped viruses and vegetative bacteria fall furthest,
# non-enveloped viruses resist, spores essentially survive, and
# methylene blue is weakest against gram-negative organisms.
EFFICACY: dict[PrtMethod, dict[PathogenClass, Fraction]] = {
    PrtMethod.AMOTOSALEN_UVA: {
        PathogenClass.ENVELOPED_VIRUS: Fraction(6),
        PathogenClass.NON_ENVELOPED_VIRUS: Fraction(2),
        PathogenClass.GRAM_POSITIVE_BACTERIA: Fraction(7),
        PathogenClass.GRAM_NEGATIVE_BACTERIA: Fraction(7),
        PathogenClass.PARASITE: Fraction(6),
        PathogenClass.BACTERIAL_SPORE: Fraction(0),
    },
    PrtMethod.RIBOFLAVIN_UV: {
        PathogenClass.ENVELOPED_VIRUS: Fraction(5),
        PathogenClass.NON_ENVELOPED_VIRUS: Fraction(3),
        PathogenClass.GRAM_POSITIVE_BACTERIA: Fraction(5),
        PathogenClass.GRAM_NEGATIVE_BACTERIA: Fraction(4),
        PathogenClass.PARASITE: Fraction(4),
        PathogenClass.BACTERIAL_SPORE: Fraction(1),
    },
    PrtMethod.METHYLENE_BLUE: {
        PathogenClass.ENVELOPED_VIRUS: Fraction(5),
        PathogenClass.NON_ENVELOPED_VIRUS: Fraction(1),
        PathogenClass.GRAM_POSITIVE_BACTERIA: Fraction(4),
        PathogenClass.GRAM_NEGATIVE_BACTERIA: Fraction(2),
        PathogenClass.PARASITE: Fraction(3),
        PathogenClass.BACTERIAL_SPORE: Fraction(0),
    },
}


def log_reduction(method: PrtMethod, pathogen_class: PathogenClass) -> Fraction:
    """Exact log10 reduction the protocol claims for one class."""
    return EFFICACY[method][pathogen_class]


def survival_fraction(method: PrtMethod, pathogen_class: PathogenClass) -> Fraction:
    """Exact fraction of organisms surviving treatment, 10^-reduction."""
    return Fraction(1, 10 ** int(log_reduction(method, pathogen_class)))


def residual_log10(method: PrtMethod, pathogen_class: PathogenClass,
                   initial_log10: Fraction) -> Fraction:
    """Log10 load remaining after treatment; negative means below one."""
    if initial_log10 < 0:
        reject("initial log10 load cannot be negative", "initial_load_out_of_range")
    return initial_log10 - log_reduction(method, pathogen_class)


def expected_survivors(method: PrtMethod, pathogen_class: PathogenClass,
                       initial_count: int) -> Fraction:
    """Exact expected surviving organisms from an initial count."""
    if initial_count < 0:
        reject("initial count cannot be negative", "initial_load_out_of_range")
    return initial_count * survival_fraction(method, pathogen_class)


class ResidualRisk(ParseableEnum):
    NEGLIGIBLE = "negligible"
    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"


# Residual log10 load band edges: at or below -3 the expected load is
# under a thousandth of an organism per unit; above 2 a hundred or
# more organisms are expected to survive.
NEGLIGIBLE_LOG10 = Fraction(-3)
LOW_LOG10 = Fraction(0)
MODERATE_LOG10 = Fraction(2)


def residual_risk(method: PrtMethod, pathogen_class: PathogenClass,
                  initial_log10: Fraction) -> ResidualRisk:
    """Band the residual load; an estimate, never a sterility claim."""
    residual = residual_log10(method, pathogen_class, initial_log10)
    if residual <= NEGLIGIBLE_LOG10:
        return ResidualRisk.NEGLIGIBLE
    if residual <= LOW_LOG10:
        return ResidualRisk.LOW
    if residual <= MODERATE_LOG10:
        return ResidualRisk.MODERATE
    return ResidualRisk.HIGH


# Post-treatment quality limits, as service policy. Platelet yield is
# counted in 10^9 platelets per unit: treatment may cost at most 15%
# of the pre-treatment yield and the unit must still carry a
# therapeutic dose. Haemolysis must stay under the 0.8% limit used
# for red-cell quality, applied here to the treated component.
MAX_YIELD_LOSS_PERCENT = Fraction(15)
MIN_PLATELET_YIELD = Fraction(240)
MAX_HAEMOLYSIS_PERCENT = Fraction(4, 5)
MAX_PERCENT = Fraction(100)


@dataclass(frozen=True)
class QualityCheck:
    """One post-treatment quality measurement set for a treatment.

    Yields are exact 10^9-platelet counts and haemolysis an exact
    percentage; either may be absent where the component does not
    call for it, but a check measuring nothing is refused.
    """

    check_id: str
    treatment_id: str
    checked_at: datetime
    checked_by: str
    pre_platelet_yield: Fraction | None = None
    post_platelet_yield: Fraction | None = None
    haemolysis_percent: Fraction | None = None
    notes: str = ""

    @property
    def yield_loss_percent(self) -> Fraction | None:
        """Exact percentage of platelet yield lost to treatment."""
        if self.pre_platelet_yield is None or self.post_platelet_yield is None:
            return None
        lost = self.pre_platelet_yield - self.post_platelet_yield
        return lost / self.pre_platelet_yield * 100


def validate_quality_check(check: QualityCheck,
                           component_type: ComponentType) -> QualityCheck:
    """Check measurements against the component; return them cleaned."""
    if (check.pre_platelet_yield is None) != (check.post_platelet_yield is None):
        reject("pre- and post-treatment yields are recorded together",
               "yield_pair_incomplete")
    if check.pre_platelet_yield is not None and check.post_platelet_yield is not None:
        if check.pre_platelet_yield <= 0 or check.post_platelet_yield < 0:
            reject("platelet yields must be positive before and non-negative after",
                   "yield_out_of_range")
        if component_type is ComponentType.PLASMA:
            reject("plasma has no platelet yield to check", "yield_not_applicable")
    elif component_type is ComponentType.PLATELETS:
        reject("a platelet check must record pre- and post-treatment yields",
               "yield_pair_incomplete")
    if check.haemolysis_percent is not None:
        if not 0 <= check.haemolysis_percent <= MAX_PERCENT:
            reject("haemolysis percent outside 0..100", "haemolysis_out_of_range")
    elif component_type is not ComponentType.PLATELETS:
        reject("this component check must record haemolysis", "haemolysis_required")
    require_aware(check.checked_at)
    return replace(check, check_id=require_identifier(check.check_id, "check_id"),
                   treatment_id=require_identifier(check.treatment_id, "treatment_id"),
                   checked_by=require_text(check.checked_by, "checked_by"),
                   notes=check.notes.strip())


@dataclass(frozen=True)
class QualityVerdict:
    """A quality check judged against the limits, with its reasons."""

    passed: bool
    reason_codes: tuple[str, ...]
    yield_loss_percent: Fraction | None
    haemolysis_percent: Fraction | None


def evaluate_quality_check(check: QualityCheck) -> QualityVerdict:
    """Judge one check; every failed limit names its own reason."""
    reasons: list[str] = []
    loss = check.yield_loss_percent
    if loss is not None and loss > MAX_YIELD_LOSS_PERCENT:
        reasons.append("platelet_yield_loss_excessive")
    if check.post_platelet_yield is not None \
            and check.post_platelet_yield < MIN_PLATELET_YIELD:
        reasons.append("platelet_yield_below_minimum")
    if check.haemolysis_percent is not None \
            and check.haemolysis_percent >= MAX_HAEMOLYSIS_PERCENT:
        reasons.append("haemolysis_excessive")
    return QualityVerdict(not reasons, tuple(reasons), loss, check.haemolysis_percent)


@dataclass(frozen=True)
class ReleaseAssessment:
    """Whether a treated unit may be released, with every reason not."""

    unit_id: str
    eligible: bool
    reason_codes: tuple[str, ...]
    verdict: QualityVerdict | None


def assess_release(unit: ComponentUnit, treatment: PathogenTreatment | None,
                   latest_check: QualityCheck | None, at: datetime) -> ReleaseAssessment:
    """Judge release of a unit on its treatment and latest quality check.

    Release needs a treatment, a passing latest quality check, and a
    unit still in a releasable status inside its (possibly capped)
    expiry. An untreated unit is simply ineligible here; whether it
    could be treated is ``assess_treatment``'s question.
    """
    require_aware(at)
    reasons: list[str] = []
    verdict = evaluate_quality_check(latest_check) if latest_check is not None else None
    if treatment is None:
        reasons.append("no_treatment")
    elif latest_check is None:
        reasons.append("quality_check_missing")
    elif verdict is not None and not verdict.passed:
        reasons.append("quality_check_failed")
    reasons.extend(_unit_state_reasons(unit, at, "unit_not_releasable"))
    return ReleaseAssessment(unit.unit_id, not reasons, tuple(reasons), verdict)
