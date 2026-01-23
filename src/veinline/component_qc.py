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

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.validation import ParseableEnum, require_exact_in_band, require_int_range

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


@dataclass(frozen=True, kw_only=True)
class _ParameterLimits:
    """Parameter, snapshotted limits, and criterion, shared by the
    specification, a sample's result, its stored measurement, and
    the monthly summary, so the four can never spell them apart."""

    parameter: QcParameter
    lower_limit: Fraction | None
    upper_limit: Fraction | None
    criterion: Fraction


@dataclass(frozen=True)
class Specification(_ParameterLimits):
    """One parameter's exact limits for one component type.

    Either limit may be absent (a one-sided specification such as
    haemoglobin content, which only has a floor). A strict limit
    excludes its bound: residual leucocytes must be *below*
    1 x 10^6 per unit, so exactly 1 fails, while a haematocrit of
    exactly 0.70 sits on an inclusive bound and passes.
    """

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
    return Specification(parameter=parameter, criterion=criterion,
                         lower_limit=Fraction(lower) if lower is not None else None,
                         upper_limit=Fraction(upper) if upper is not None else None,
                         upper_strict=upper_strict)


_LEUCOCYTE = _spec(QcParameter.LEUCOCYTE_COUNT, None, "1", CRITERION_90, upper_strict=True)

# Specification table per component. Only the parameters that define
# a component are sampled for it: pH defines platelet viability at
# end of shelf life and means nothing for frozen plasma, while
# haemoglobin content defines a red-cell dose. Plasma and
# cryoprecipitate carry a residual platelet ceiling instead of a
# platelet dose floor. Volumes bracket the typical volumes in
# ``COMPONENT_SPECS`` so the two tables cannot tell different stories.
_PANELS: dict[ComponentType, tuple[Specification, ...]] = {
    ComponentType.WHOLE_BLOOD: (
        _spec(QcParameter.VOLUME, "405", "495", CRITERION_90),
        _spec(QcParameter.HAEMOGLOBIN, "45", None, CRITERION_90),
        _spec(QcParameter.HAEMATOCRIT, "0.35", "0.45", CRITERION_75),
        ),
    ComponentType.RED_CELLS: (
        _spec(QcParameter.VOLUME, "220", "340", CRITERION_75),
        _spec(QcParameter.HAEMOGLOBIN, "40", None, CRITERION_90),
        _spec(QcParameter.HAEMATOCRIT, "0.50", "0.70", CRITERION_90),
        ),
    ComponentType.PLASMA: (
        _spec(QcParameter.VOLUME, "200", "350", CRITERION_75),
        _spec(QcParameter.PLATELET_COUNT, None, "15", CRITERION_75),
        ),
    ComponentType.PLATELETS: (
        _spec(QcParameter.VOLUME, "150", "400", CRITERION_75),
        _spec(QcParameter.PLATELET_COUNT, "240", None, CRITERION_90),
        _spec(QcParameter.PH, "6.4", "7.4", CRITERION_90)),
    ComponentType.CRYOPRECIPITATE: (
        _spec(QcParameter.VOLUME, "10", "20", CRITERION_75),
        ),
}

# Residual leucocytes close every panel: the strict <1 x 10^6 limit
# is the one specification no leucodepleted component escapes.
SPECIFICATIONS = {component: (*panel, _LEUCOCYTE)
                  for component, panel in _PANELS.items()}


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
class ParameterResult(_ParameterLimits):
    """One measurement judged against its snapshotted limits."""

    value: Fraction
    passed: bool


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
        ParameterResult(seen[spec.parameter], spec.contains(seen[spec.parameter]),
                        parameter=spec.parameter, lower_limit=spec.lower_limit,
                        upper_limit=spec.upper_limit, criterion=spec.criterion)
        for spec in SPECIFICATIONS[component])
    reasons = tuple(f"{result.parameter.value}_out_of_spec"
                    for result in results if not result.passed)
    return SampleVerdict(SampleOutcome.FAIL if reasons else SampleOutcome.PASS,
                         results, reason_codes=reasons)


# --- Sampling plan -----------------------------------------------------
#
# The monthly rule is the classic component-QC rule: sample 1% of
# production or four units a month, whichever is greater, so a small
# service still accumulates evidence and a large one samples in
# proportion. It is capped at production itself -- a month that made
# two cryoprecipitates cannot sample four -- and a month that made
# none requires none, rather than failing a plan for stock that
# never existed. Oversampling is allowed and reported, never trimmed.
MIN_MONTHLY_SAMPLES = 4
SAMPLE_FRACTION = Fraction(1, 100)


def _require_count(value: int, field: str) -> int:
    if isinstance(value, bool):
        reject(f"{field} must be a whole count", f"bad_{field}")
    return require_int_range(value, field, minimum=0, maximum=10_000_000)


def required_samples(production: int) -> int:
    """Units to sample from a month's production: 1% or 4, capped."""
    checked = _require_count(production, "production")
    if checked == 0:
        return 0
    one_percent = -(-checked // 100)  # ceiling: 101 units need 2 samples
    return min(checked, max(MIN_MONTHLY_SAMPLES, one_percent))


@dataclass(frozen=True)
class SamplingPlan:
    """A month's sampling obligation against what was sampled."""

    production: int
    required: int
    sampled: int
    shortfall: int
    sampled_fraction: Fraction | None
    met: bool


def sampling_plan(production: int, sampled: int) -> SamplingPlan:
    """Judge ``sampled`` against the 1%-or-4 rule for ``production``."""
    checked_sampled = _require_count(sampled, "sampled")
    required = required_samples(production)
    fraction = Fraction(checked_sampled, production) if production else None
    return SamplingPlan(production, required, checked_sampled,
                        max(required - checked_sampled, 0), fraction,
                        checked_sampled >= required)


_MONTH_SPELLING_LENGTH = 7  # YYYY-MM, no loose spellings
_MONTHS_PER_YEAR = 12


def parse_month(text: str) -> tuple[int, int]:
    """A ``YYYY-MM`` month as (year, month), refusing loose spellings."""
    cleaned = text.strip()
    year, dash, month = cleaned.partition("-")
    if len(cleaned) != _MONTH_SPELLING_LENGTH or dash != "-" \
            or not year.isdigit() or not month.isdigit() \
            or not 1 <= int(month) <= _MONTHS_PER_YEAR or int(year) < 1:
        reject(f"month {text!r} is not spelled YYYY-MM", "bad_month")
    return int(year), int(month)


def month_bounds(text: str) -> tuple[datetime, datetime]:
    """UTC instants bounding a ``YYYY-MM`` month, end exclusive."""
    year, month = parse_month(text)
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    end = datetime(year + (month == _MONTHS_PER_YEAR),
                   month % _MONTHS_PER_YEAR + 1, 1, tzinfo=timezone.utc)
    return start, end


# --- Monthly pass rate and process capability --------------------------


def pass_rate(passed: int, tested: int) -> Fraction | None:
    """Exact fraction meeting a limit; ``None`` when nothing tested."""
    _require_count(passed, "passed")
    _require_count(tested, "tested")
    if passed > tested:
        reject("passed cannot exceed tested", "passed_exceeds_tested")
    return Fraction(passed, tested) if tested else None


def criterion_met(passed: int, tested: int, criterion: Fraction) -> bool | None:
    """Whether the exact pass rate reaches its 75%/90% criterion.

    Exactly on the criterion meets it: 9 of 10 against 90% and 3 of
    4 against 75% both pass, decided on fractions, not percentages
    rounded for display. Nothing tested is not a pass or a fail.
    """
    rate = pass_rate(passed, tested)
    return None if rate is None else rate >= criterion


# Capability thresholds: Cpk at or above 4/3 is a capable process
# (the nearer limit is at least four standard deviations away),
# 1 to 4/3 is marginal, below 1 the process routinely makes
# out-of-specification units however good this month's sample looked.
_MIN_SPREAD_VALUES = 2  # a sample variance needs at least a pair
CAPABLE_CPK = 4 / 3
MARGINAL_CPK = 1.0


def capability_indices(spec: Specification, mean: Fraction,
                       sample_variance: Fraction | None) -> tuple[float | None, float | None]:
    """Cp and Cpk for a specification, as documented approximations.

    Cp = (upper - lower) / 6s measures spread against a two-sided
    specification and is ``None`` for one-sided limits, where spread
    alone says nothing. Cpk is the smaller of (upper - mean) / 3s
    and (mean - lower) / 3s over whichever limits exist, so it
    punishes a process centred near one limit. Here s is the sample
    standard deviation: the square root of the exact sample variance,
    which is generally irrational, so the indices are floats while
    every input to them stays exact. Fewer than two values, or zero
    variance, leaves capability undefined (``None``) rather than
    infinite -- identical readings prove the gauge, not the process.
    """
    if sample_variance is None or sample_variance == 0:
        return None, None
    spread = math.sqrt(float(sample_variance))
    cp = None
    if spec.lower_limit is not None and spec.upper_limit is not None:
        cp = float(spec.upper_limit - spec.lower_limit) / (6 * spread)
    sides = []
    if spec.upper_limit is not None:
        sides.append(float(spec.upper_limit - mean) / (3 * spread))
    if spec.lower_limit is not None:
        sides.append(float(mean - spec.lower_limit) / (3 * spread))
    return cp, min(sides)


def capability_class(cpk: float | None) -> str:
    """Capable / marginal / incapable / not assessed, from Cpk."""
    if cpk is None:
        return "not_assessed"
    if cpk >= CAPABLE_CPK:
        return "capable"
    return "marginal" if cpk >= MARGINAL_CPK else "incapable"


@dataclass(frozen=True)
class ParameterSummary(_ParameterLimits):
    """One parameter's month: pass rate, exact figures, capability."""

    component_type: ComponentType
    tested: int
    passed: int
    failed: int
    pass_rate: Fraction | None
    criterion_met: bool | None
    mean: Fraction | None
    sample_variance: Fraction | None
    minimum: Fraction | None
    maximum: Fraction | None
    cp: float | None
    cpk: float | None
    capability: str


def summarise_parameter(component: ComponentType, parameter: QcParameter,
                        values: tuple[Fraction, ...]) -> ParameterSummary:
    """Summarise a month's values for one parameter exactly.

    Mean and sample variance (denominator n-1, because the sample
    estimates the month's process) are exact fractions; only Cp/Cpk
    pass through the square root documented in
    ``capability_indices``. An empty month reports counts of zero
    and ``None`` figures rather than inventing a rate.
    """
    spec = specification_for(component, parameter)
    checked = tuple(require_exact_in_band(value, parameter.value,
                                          parameter.plausible_band) for value in values)
    passed = sum(1 for value in checked if spec.contains(value))
    mean = sum(checked, Fraction(0)) / len(checked) if checked else None
    variance = None
    if mean is not None and len(checked) >= _MIN_SPREAD_VALUES:
        variance = sum(((value - mean) ** 2 for value in checked),
                       Fraction(0)) / (len(checked) - 1)
    cp, cpk = (capability_indices(spec, mean, variance)
               if mean is not None else (None, None))
    return ParameterSummary(
        component, len(checked), passed, len(checked) - passed,
        pass_rate(passed, len(checked)),
        criterion_met(passed, len(checked), spec.criterion),
        mean, variance, min(checked) if checked else None,
        max(checked) if checked else None, cp, cpk, capability_class(cpk),
        parameter=parameter, lower_limit=spec.lower_limit,
        upper_limit=spec.upper_limit, criterion=spec.criterion)


@dataclass(frozen=True)
class ComponentQcSample(Reasoned, Noted):
    """One sampled unit and the verdict its panel earned."""

    sample_id: str
    unit_id: str
    component_type: ComponentType
    sampled_at: datetime
    outcome: SampleOutcome
    actor: str


@dataclass(frozen=True)
class ComponentQcMeasurement(_ParameterLimits):
    """One stored measurement with the limits it was judged against."""

    sample_id: str
    value: Fraction
    passed: bool
