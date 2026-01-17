"""Component quality-control sampling against specification limits.

Production QC asks a different question from laboratory QC: not
"is the analyser in control" but "does the component we made meet
its specification, month after month". A sample of finished units
is measured destructively (or from an integral segment) for the
parameters that define each component -- volume, haemoglobin
content, haematocrit, platelet count, residual leucocytes, pH --
and each measurement is judged against an exact specification
limit. The month is then judged as a process: what fraction of
sampled units met each limit, against a 75% or 90% criterion, and
how capable the process is of staying inside the limits.

Every measured value and limit is an exact ``Fraction`` parsed from
the operator's decimal spelling, so a haematocrit of exactly 0.70
or a leucocyte count of exactly 1 x 10^6 per unit is decided by
arithmetic. The one deliberate approximation is the capability
indices Cp/Cpk, whose standard deviation is a square root of the
exact sample variance; that is documented where they are computed.

The limits below are this service's policy defaults for
leucodepleted components, in the shape of the usual European
component specifications. They live in one table so a policy
revision is one reviewable change, and each recorded measurement
snapshots the limits it was judged against, so history is never
re-judged under a later table.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.records import Reasoned
from veinline.validation import ParseableEnum, require_exact_in_band

# The two pass-rate criteria: a parameter marked 90% must be met by
# at least nine sampled units in ten over the month, a 75% parameter
# by at least three in four. Safety-defining parameters (haemoglobin
# content, residual leucocytes, platelet dose, pH) carry 90%;
# dimensional and residual parameters carry 75%.
CRITERION_75 = Fraction(3, 4)
CRITERION_90 = Fraction(9, 10)


class QcParameter(ParseableEnum):
    VOLUME = "volume_ml"
    HAEMOGLOBIN = "haemoglobin_g"
    HAEMATOCRIT = "haematocrit"
    PLATELET_COUNT = "platelet_count_1e9"
    LEUCOCYTE_COUNT = "leucocyte_count_1e6"
    PH = "ph"

    @property
    def unit_label(self) -> str:
        """How the parameter's exact value is spelled to operators."""
        return _UNIT_LABELS[self]

    @property
    def plausible_band(self) -> tuple[Fraction, Fraction]:
        """Recordable range; outside it a keying slip is assumed.

        Haematocrit is a fraction, so 60 (a percent spelling) is
        refused rather than read as sixty; pH cannot leave 0..14;
        counts cannot be negative. Nothing is clamped into range.
        """
        return _PLAUSIBLE_BANDS[self]


_UNIT_LABELS = {
    QcParameter.VOLUME: "ml", QcParameter.HAEMOGLOBIN: "g/unit",
    QcParameter.HAEMATOCRIT: "fraction", QcParameter.PLATELET_COUNT: "x10^9/unit",
    QcParameter.LEUCOCYTE_COUNT: "x10^6/unit", QcParameter.PH: "pH units",
}
_PLAUSIBLE_BANDS = {
    QcParameter.VOLUME: (Fraction(1), Fraction(2000)),
    QcParameter.HAEMOGLOBIN: (Fraction(0), Fraction(150)),
    QcParameter.HAEMATOCRIT: (Fraction(0), Fraction(1)),
    QcParameter.PLATELET_COUNT: (Fraction(0), Fraction(2000)),
    QcParameter.LEUCOCYTE_COUNT: (Fraction(0), Fraction(10000)),
    QcParameter.PH: (Fraction(0), Fraction(14)),
}


@dataclass(frozen=True)
class Specification:
    """One parameter's exact limits for one component type.

    Either limit may be absent (a one-sided specification such as
    haemoglobin content, which only has a floor). A strict limit
    excludes its bound: residual leucocytes must be *below*
    1 x 10^6 per unit, so exactly 1 fails, while a haematocrit of
    exactly 0.70 sits on an inclusive bound and passes.
    """

    parameter: QcParameter
    lower_limit: Fraction | None
    upper_limit: Fraction | None
    criterion: Fraction
    lower_strict: bool = False
    upper_strict: bool = False

    def contains(self, value: Fraction) -> bool:
        """True when ``value`` meets both limits, strictness included."""
        below = self.lower_limit is not None and (
            value < self.lower_limit or (self.lower_strict and value == self.lower_limit))
        above = self.upper_limit is not None and (
            value > self.upper_limit or (self.upper_strict and value == self.upper_limit))
        return not (below or above)


def _spec(parameter: QcParameter, lower: str | None, upper: str | None,
          criterion: Fraction, *, upper_strict: bool = False) -> Specification:
    return Specification(parameter,
                         Fraction(lower) if lower is not None else None,
                         Fraction(upper) if upper is not None else None,
                         criterion, upper_strict=upper_strict)


_LEUCOCYTE = _spec(QcParameter.LEUCOCYTE_COUNT, None, "1", CRITERION_90, upper_strict=True)

# Specification table per component. Only the parameters that define
# a component are sampled for it: pH defines platelet viability at
# end of shelf life and means nothing for frozen plasma, while
# haemoglobin content defines a red-cell dose. Plasma and
# cryoprecipitate carry a residual platelet ceiling instead of a
# platelet dose floor. Volumes bracket the typical volumes in
# ``COMPONENT_SPECS`` so the two tables cannot tell different stories.
SPECIFICATIONS: dict[ComponentType, tuple[Specification, ...]] = {
    ComponentType.WHOLE_BLOOD: (
        _spec(QcParameter.VOLUME, "405", "495", CRITERION_90),
        _spec(QcParameter.HAEMOGLOBIN, "45", None, CRITERION_90),
        _spec(QcParameter.HAEMATOCRIT, "0.35", "0.45", CRITERION_75),
        _LEUCOCYTE),
    ComponentType.RED_CELLS: (
        _spec(QcParameter.VOLUME, "220", "340", CRITERION_75),
        _spec(QcParameter.HAEMOGLOBIN, "40", None, CRITERION_90),
        _spec(QcParameter.HAEMATOCRIT, "0.50", "0.70", CRITERION_90),
        _LEUCOCYTE),
    ComponentType.PLASMA: (
        _spec(QcParameter.VOLUME, "200", "350", CRITERION_75),
        _spec(QcParameter.PLATELET_COUNT, None, "15", CRITERION_75),
        _LEUCOCYTE),
    ComponentType.PLATELETS: (
        _spec(QcParameter.VOLUME, "150", "400", CRITERION_75),
        _spec(QcParameter.PLATELET_COUNT, "240", None, CRITERION_90),
        _LEUCOCYTE,
        _spec(QcParameter.PH, "6.4", "7.4", CRITERION_90)),
    ComponentType.CRYOPRECIPITATE: (
        _spec(QcParameter.VOLUME, "10", "20", CRITERION_75),
        _LEUCOCYTE),
}


def specifications_for(component: ComponentType) -> tuple[Specification, ...]:
    """The closed parameter panel sampled for ``component``."""
    return SPECIFICATIONS[component]


def specification_for(component: ComponentType, parameter: QcParameter) -> Specification:
    """One parameter's specification, refusing un-sampled parameters."""
    spec = next((item for item in SPECIFICATIONS[component]
                 if item.parameter is parameter), None)
    if spec is None:
        reject(f"{parameter.value} is not sampled for {component.value}",
               "parameter_not_sampled")
    return spec


class SampleOutcome(ParseableEnum):
    PASS = "pass"
    FAIL = "fail"


@dataclass(frozen=True)
class ParameterResult:
    """One measurement judged against its snapshotted limits."""

    parameter: QcParameter
    value: Fraction
    passed: bool
    lower_limit: Fraction | None
    upper_limit: Fraction | None
    criterion: Fraction


@dataclass(frozen=True)
class SampleVerdict(Reasoned):
    """A sampled unit's outcome; failure is a verdict, not an error."""

    outcome: SampleOutcome
    results: tuple[ParameterResult, ...]

    @property
    def passed(self) -> bool:
        return self.outcome is SampleOutcome.PASS


def assess_sample(component: ComponentType,
                  measurements: tuple[tuple[QcParameter, Fraction], ...]) -> SampleVerdict:
    """Judge one sampled unit against its component's full panel.

    The panel is closed: a missing parameter, a duplicated one, or
    a parameter this component is not sampled for are recording
    errors and raise, so a partial panel can never pass by omission.
    A value outside its limits is a failed sample with one reason
    code per failed parameter, recorded as evidence.
    """
    panel = {spec.parameter: spec for spec in SPECIFICATIONS[component]}
    seen: dict[QcParameter, Fraction] = {}
    for parameter, value in measurements:
        if parameter not in panel:
            reject(f"{parameter.value} is not sampled for {component.value}",
                   "parameter_not_sampled")
        if parameter in seen:
            reject(f"{parameter.value} measured twice for one sample",
                   "duplicate_measurement")
        seen[parameter] = require_exact_in_band(value, parameter.value,
                                                parameter.plausible_band)
    missing = [parameter.value for parameter in panel if parameter not in seen]
    if missing:
        reject(f"sample for {component.value} is missing {', '.join(missing)}",
               "measurements_missing")
    results = tuple(
        ParameterResult(spec.parameter, seen[spec.parameter],
                        spec.contains(seen[spec.parameter]),
                        spec.lower_limit, spec.upper_limit, spec.criterion)
        for spec in SPECIFICATIONS[component])
    reasons = tuple(f"{result.parameter.value}_out_of_spec"
                    for result in results if not result.passed)
    return SampleVerdict(SampleOutcome.FAIL if reasons else SampleOutcome.PASS,
                         results, reason_codes=reasons)
