"""Pathogen log-reduction and residual-risk assessment.

Methods, protocols, and treatment records live in
veinline.pathogen_protocol and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.components import ComponentUnit
from veinline.failures import reject
from veinline.lab_qc import parse_exact_fraction  # noqa: F401 - re-exported
from veinline.pathogen_protocol import (
    NEXT_STEP_CAP_HOURS,
    PLATELET_CAP_HOURS,
    PROTOCOLS,
    RIBOFLAVIN_PLATELET_CAP_HOURS,
    PathogenTreatment,
    PrtMethod,
    PrtProtocol,
    TreatmentAssessment,
    _unit_state_reasons,
    applicable_methods,
    assess_treatment,
    build_treatment,
    capped_expiry,
    protocol_for,
    require_protocol,
    validate_treatment,
)
from veinline.records import Noted
from veinline.timeutil import require_aware
from veinline.validation import ParseableEnum, require_identifier, require_text

__all__ = [
    "EFFICACY",
    "LOW_LOG10",
    "MAX_HAEMOLYSIS_PERCENT",
    "MAX_PERCENT",
    "MAX_YIELD_LOSS_PERCENT",
    "MIN_PLATELET_YIELD",
    "MODERATE_LOG10",
    "NEGLIGIBLE_LOG10",
    "NEXT_STEP_CAP_HOURS",
    "PLATELET_CAP_HOURS",
    "PROTOCOLS",
    "RIBOFLAVIN_PLATELET_CAP_HOURS",
    "PathogenClass",
    "PathogenTreatment",
    "PrtMethod",
    "PrtProtocol",
    "QualityCheck",
    "QualityVerdict",
    "ReleaseAssessment",
    "ResidualRisk",
    "TreatmentAssessment",
    "applicable_methods",
    "assess_release",
    "assess_treatment",
    "build_treatment",
    "capped_expiry",
    "evaluate_quality_check",
    "expected_survivors",
    "log_reduction",
    "protocol_for",
    "require_protocol",
    "residual_log10",
    "residual_risk",
    "survival_fraction",
    "validate_quality_check",
    "validate_treatment",
]

# Platelet shelf life is short, so a treated platelet unit is capped
# days after treatment rather than trusting the collection expiry;
# methylene-blue plasma and riboflavin whole blood must move on to
# freezing or component preparation within a day. Amotosalen and
# riboflavin plasma are frozen after treatment, so their collection
# expiry stands (cap None).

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
class QualityCheck(Noted):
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
