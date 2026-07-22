"""Cold-chain excursion, probe statistics, and thermal mapping.

Split from veinline.cold_chain, which keeps bands, alarms, and
qualification and re-exports these names."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from veinline.blood import COMPONENT_SPECS, ComponentType
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.validation import (
    ParseableEnum,
    require_exact_in_band,
    require_identifier,
    require_int_range,
)

# Plausibility window shared with the temperature record: wider than
# every storage band, narrow enough to refuse a Fahrenheit slip.
_PLAUSIBLE = (Fraction(-60), Fraction(60))


def band_for(component: ComponentType) -> tuple[Fraction, Fraction]:
    """The component's storage band as exact fractions, bounds included."""
    spec = COMPONENT_SPECS[component]
    return Fraction(str(spec.storage_min_celsius)), Fraction(str(spec.storage_max_celsius))


def exact_celsius(value: Fraction, field: str) -> Fraction:
    """One exact temperature inside the plausible window."""
    return require_exact_in_band(value, field, _PLAUSIBLE)


class QualificationOutcome(ParseableEnum):
    QUALIFIED = "qualified"
    FAILED = "failed"


@dataclass(frozen=True, kw_only=True)
class _Verdict(Reasoned):
    """Outcome plus its reason codes, shared by verdicts and records."""

    outcome: QualificationOutcome


_ACTIVATION_ENERGY_J_PER_MOL = 83144.0
_GAS_CONSTANT_J_PER_MOL_K = 8.314462618


def mean_kinetic_temperature(readings: tuple[Fraction, ...]) -> float:
    """MKT in Celsius of exact readings; see the constants above."""
    if not readings:
        reject("mean kinetic temperature needs at least one reading", "no_temperature_readings")
    ratio = _ACTIVATION_ENERGY_J_PER_MOL / _GAS_CONSTANT_J_PER_MOL_K
    terms = [math.exp(-ratio / (float(reading) + 273.15)) for reading in readings]
    return -ratio / math.log(sum(terms) / len(terms)) - 273.15


def _mean(values: tuple[Fraction, ...]) -> Fraction:
    return sum(values, Fraction(0)) / len(values)


def _variance(values: tuple[Fraction, ...], mean: Fraction) -> Fraction:
    """Population variance: a mapping study is the whole population."""
    return sum(((value - mean) ** 2 for value in values), Fraction(0)) / len(values)


def _median(values: tuple[Fraction, ...]) -> Fraction:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


class ExcursionDisposition(ParseableEnum):
    ACCEPT = "accept"
    QUARANTINE = "quarantine"
    REJECT = "reject"


# Degree-hour budget per component: the exact area outside the band a
# load may accumulate before quality review (quarantine), and twice
# the budget, or any reading more than the hard deviation beyond the
# band, rejects outright however brief.
DEGREE_HOUR_BUDGETS: dict[ComponentType, Fraction] = {
    ComponentType.WHOLE_BLOOD: Fraction(4), ComponentType.RED_CELLS: Fraction(4),
    ComponentType.PLASMA: Fraction(8), ComponentType.PLATELETS: Fraction(2),
    ComponentType.CRYOPRECIPITATE: Fraction(8)}
HARD_DEVIATION_CELSIUS = Fraction(5)
MIN_MAPPING_PROBES = 3
MIN_MAPPING_READINGS = 2


@dataclass(frozen=True, kw_only=True)
class _DegreeHours:
    """Exact degree-hours split above/below the band."""

    degree_hours_above: Fraction
    degree_hours_below: Fraction


@dataclass(frozen=True, kw_only=True)
class _TemperatureFigures:
    """Exact mean/variance/extremes of a reading set."""

    mean_celsius: Fraction
    variance_celsius2: Fraction
    minimum_celsius: Fraction
    maximum_celsius: Fraction


@dataclass(frozen=True)
class ExcursionAssessment(_DegreeHours):
    minutes_outside_band: Fraction
    peak_deviation_celsius: Fraction
    budget_degree_hours: Fraction
    disposition: ExcursionDisposition

    @property
    def degree_hours_total(self) -> Fraction:
        return self.degree_hours_above + self.degree_hours_below


def assess_excursion(component: ComponentType, readings: tuple[Fraction, ...], *,
                     interval_minutes: int) -> ExcursionAssessment:
    """Exact degree-hours outside the band, step-hold between samples.

    Each reading except the last holds for one interval, matching the
    transport assessment: logger samples say nothing about the
    temperature between them, and interpolating would invent area.
    Degree-hours split above/below because freezing and warming harm
    differently, even though the budget judges their sum.
    """
    if not readings:
        reject("excursion assessment needs at least one reading", "no_temperature_readings")
    require_int_range(interval_minutes, "interval_minutes", minimum=1, maximum=1440)
    band_low, band_high = band_for(component)
    checked = tuple(exact_celsius(reading, "reading") for reading in readings)
    hours = Fraction(interval_minutes, 60)
    above = sum((max(reading - band_high, Fraction(0)) * hours
                 for reading in checked[:-1]), Fraction(0))
    below = sum((max(band_low - reading, Fraction(0)) * hours
                 for reading in checked[:-1]), Fraction(0))
    outside = sum(1 for reading in checked[:-1] if not band_low <= reading <= band_high)
    peak = max(max(reading - band_high, band_low - reading, Fraction(0))
               for reading in checked)
    budget = DEGREE_HOUR_BUDGETS[component]
    total = above + below
    if peak > HARD_DEVIATION_CELSIUS or total > 2 * budget:
        disposition = ExcursionDisposition.REJECT
    elif total > budget:
        disposition = ExcursionDisposition.QUARANTINE
    else:
        disposition = ExcursionDisposition.ACCEPT
    return ExcursionAssessment(Fraction(outside * interval_minutes), peak, budget,
                               disposition, degree_hours_above=above,
                               degree_hours_below=below)


@dataclass(frozen=True)
class ProbeSeries:
    probe_id: str
    readings: tuple[Fraction, ...]


@dataclass(frozen=True)
class ProbeStats(_TemperatureFigures, _DegreeHours):
    probe_id: str
    reading_count: int


@dataclass(frozen=True, kw_only=True)
class _MappingFigures(_TemperatureFigures):
    """Whole-study figures shared by the assessment and its record."""

    reading_count: int
    median_celsius: Fraction
    hot_probe: str
    cold_probe: str
    uniformity_celsius: Fraction
    in_band_fraction: Fraction
    mean_kinetic_temperature_celsius: float


@dataclass(frozen=True)
class MappingAssessment(_Verdict, _MappingFigures):
    probes: tuple[ProbeStats, ...]
    excursion: ExcursionAssessment


def assess_mapping(component: ComponentType, series: tuple[ProbeSeries, ...], *,
                   interval_minutes: int) -> MappingAssessment:
    """Judge a spatial mapping study: uniformity, spots, and band.

    At least three probes sampling the same number of readings are
    required -- fewer cannot name a hot and cold spot honestly. The
    study qualifies only when every reading sits in band, probe means
    span at most half the band width, and MKT stays in band. The
    excursion figures are the worst probe's, because stock sits at
    the worst location, not at the average one.
    """
    if len(series) < MIN_MAPPING_PROBES:
        reject("temperature mapping needs at least three probes", "too_few_mapping_probes")
    counts = {len(probe.readings) for probe in series}
    if len(counts) != 1 or counts.pop() < MIN_MAPPING_READINGS:
        reject("mapping probes must each carry the same number of readings, at least two",
               "mapping_reading_counts_differ")
    ids = [require_identifier(probe.probe_id, "probe_id") for probe in series]
    if len(set(ids)) != len(ids):
        reject("mapping probe identifiers must be unique", "duplicate_mapping_probe")
    band_low, band_high = band_for(component)
    stats: list[ProbeStats] = []
    excursions: list[ExcursionAssessment] = []
    for probe, probe_id in zip(series, ids, strict=True):
        readings = tuple(exact_celsius(reading, "reading") for reading in probe.readings)
        mean = _mean(readings)
        excursion = assess_excursion(component, readings, interval_minutes=interval_minutes)
        excursions.append(excursion)
        stats.append(ProbeStats(probe_id, len(readings), mean_celsius=mean,
                                variance_celsius2=_variance(readings, mean),
                                minimum_celsius=min(readings), maximum_celsius=max(readings),
                                degree_hours_above=excursion.degree_hours_above,
                                degree_hours_below=excursion.degree_hours_below))
    every = tuple(reading for probe in series for reading in probe.readings)
    mean = _mean(every)
    hot = max(stats, key=lambda probe: (probe.mean_celsius, probe.probe_id))
    cold = min(stats, key=lambda probe: (probe.mean_celsius, probe.probe_id))
    uniformity = hot.mean_celsius - cold.mean_celsius
    in_band = sum(1 for reading in every if band_low <= reading <= band_high)
    mkt = mean_kinetic_temperature(every)
    reasons: list[str] = []
    if in_band < len(every):
        reasons.append("mapping_readings_out_of_band")
    if uniformity > (band_high - band_low) / 2:
        reasons.append("mapping_uniformity_too_wide")
    if not float(band_low) <= mkt <= float(band_high):
        reasons.append("mean_kinetic_temperature_out_of_band")
    worst = max(excursions, key=lambda item: item.degree_hours_total)
    if worst.disposition is not ExcursionDisposition.ACCEPT:
        reasons.append("excursion_impact_not_acceptable")
    return MappingAssessment(
        tuple(stats), worst, reading_count=len(every), mean_celsius=mean,
        variance_celsius2=_variance(every, mean), median_celsius=_median(every),
        minimum_celsius=min(every), maximum_celsius=max(every), hot_probe=hot.probe_id,
        cold_probe=cold.probe_id, uniformity_celsius=uniformity,
        in_band_fraction=Fraction(in_band, len(every)),
        mean_kinetic_temperature_celsius=mkt,
        outcome=(QualificationOutcome.FAILED if reasons
                 else QualificationOutcome.QUALIFIED),
        reason_codes=tuple(reasons))


@dataclass(frozen=True)
class MappingStudy(_Verdict, _MappingFigures, _DegreeHours, Noted):
    """One recorded mapping study and its exact summary statistics."""

    mapping_id: str
    equipment_id: str
    component_type: ComponentType
    started_at: datetime
    interval_minutes: int
    probe_count: int
    disposition: ExcursionDisposition
    actor: str


@dataclass(frozen=True)
class MappingProbe(ProbeStats):
    """A probe's statistics filed under its mapping study."""

    mapping_id: str
