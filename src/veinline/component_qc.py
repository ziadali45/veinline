"""Component QC sampling plans, capability, and summaries.

Parameters, specifications, and sample verdicts live in
veinline.component_qc_specs and are re-exported here."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.component_qc_specs import (
    CRITERION_75,
    CRITERION_90,
    SPECIFICATIONS,
    ParameterResult,
    QcParameter,
    SampleOutcome,
    SampleVerdict,
    Specification,
    _ParameterLimits,
    assess_sample,
    specification_for,
    specifications_for,
)
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.validation import require_exact_in_band, require_int_range

__all__ = [
    "CAPABLE_CPK",
    "CRITERION_75",
    "CRITERION_90",
    "MARGINAL_CPK",
    "MIN_MONTHLY_SAMPLES",
    "SAMPLE_FRACTION",
    "SPECIFICATIONS",
    "ComponentQcMeasurement",
    "ComponentQcSample",
    "ParameterResult",
    "ParameterSummary",
    "QcParameter",
    "SampleOutcome",
    "SampleVerdict",
    "SamplingPlan",
    "Specification",
    "assess_sample",
    "capability_class",
    "capability_indices",
    "criterion_met",
    "month_bounds",
    "parse_month",
    "pass_rate",
    "required_samples",
    "sampling_plan",
    "specification_for",
    "specifications_for",
    "summarise_parameter",
]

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
