"""Cold-chain qualification of blood storage equipment.

A fridge, freezer, or platelet incubator earns trust in three stages:
installation qualification (IQ) proves it arrived and was installed as
specified, operational qualification (OQ) proves it holds its band and
alarms correctly when challenged empty, and performance qualification
(PQ) proves it does so under routine load. Each stage has a closed
protocol of checks; a missing or failed check is a failed
qualification, recorded as such, never a partial pass.

Temperatures here are exact ``Fraction`` values parsed from the
operator's decimal spelling, so margins and statistics below carry no
binary-float rounding. The one deliberate approximation is mean
kinetic temperature, whose Arrhenius exponential is transcendental;
its constants and formula are documented where it is computed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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


class QualificationStage(ParseableEnum):
    IQ = "iq"
    OQ = "oq"
    PQ = "pq"

    @property
    def prerequisite(self) -> QualificationStage | None:
        """Stage that must already have passed; IQ stands alone."""
        return {QualificationStage.IQ: None, QualificationStage.OQ: QualificationStage.IQ,
                QualificationStage.PQ: QualificationStage.OQ}[self]


class CheckResult(ParseableEnum):
    PASS = "pass"
    FAIL = "fail"


# Closed protocol per stage. The items are the qualification: adding
# one is a protocol revision, and an unlisted item is refused rather
# than filed, so a typo cannot masquerade as evidence.
PROTOCOLS: dict[QualificationStage, tuple[str, ...]] = {
    QualificationStage.IQ: (
        "installed_per_spec", "utilities_connected", "calibration_certificates",
        "documentation_complete", "safety_checks"),
    QualificationStage.OQ: (
        "empty_chamber_mapping", "alarm_challenge", "door_open_recovery",
        "power_failure_recovery", "setpoint_control"),
    QualificationStage.PQ: (
        "loaded_mapping", "routine_load_performance", "alarm_response_drill",
        "excursion_procedure", "staff_training_current"),
}


class Season(ParseableEnum):
    WINTER = "winter"
    SPRING = "spring"
    SUMMER = "summer"
    AUTUMN = "autumn"


def season_of(day: date) -> Season:
    """Meteorological season of a date; December belongs to winter."""
    return (Season.WINTER, Season.SPRING, Season.SUMMER, Season.AUTUMN)[day.month % 12 // 3]


def next_seasonal_due(performed_on: date) -> date:
    """Start of the next extreme season at least 90 days out.

    PQ is seasonal because a cabinet mapped in a mild spring has not
    proved itself against summer heat or winter cold: requalification
    falls due on the next 1 June or 1 December that is at least 90
    days after the study, so the opposite extreme is always covered
    within roughly three to nine months.
    """
    earliest = performed_on + timedelta(days=90)
    candidates = [date(year, month, 1) for year in (earliest.year, earliest.year + 1)
                  for month in (6, 12)]
    return min(day for day in candidates if day >= earliest)


def requalification_due(stage: QualificationStage, performed_on: date) -> date | None:
    """When a passed stage falls due again; IQ is once, OQ annual."""
    if stage is QualificationStage.IQ:
        return None
    if stage is QualificationStage.PQ:
        return next_seasonal_due(performed_on)
    try:
        return performed_on.replace(year=performed_on.year + 1)
    except ValueError:  # 29 February requalifies on 28 February
        return performed_on.replace(year=performed_on.year + 1, day=28)


# Alarms must trip strictly inside the band, with at least this much
# warning before the band itself is breached, and must sound within
# the delay bound or the warning arrives after the excursion.
ALARM_MARGIN_CELSIUS = Fraction(1, 2)
MAX_ALARM_DELAY_MINUTES = 15


@dataclass(frozen=True)
class AlarmAssessment(Reasoned):
    valid: bool
    low_margin_celsius: Fraction
    high_margin_celsius: Fraction


def assess_alarm(component: ComponentType, *, setpoint: Fraction, alarm_low: Fraction,
                 alarm_high: Fraction, delay_minutes: int) -> AlarmAssessment:
    """Judge alarm thresholds against the band and the setpoint.

    Margins are exact distances from each threshold to its band bound.
    A threshold outside the band, inverted around the setpoint, too
    close to a bound to warn in time, or delayed too long each carry
    their own reason code; every fault found is reported, not just
    the first, so one visit can fix them all.
    """
    band_low, band_high = band_for(component)
    for field, value in (("setpoint", setpoint), ("alarm_low", alarm_low),
                         ("alarm_high", alarm_high)):
        exact_celsius(value, field)
    require_int_range(delay_minutes, "alarm_delay_minutes", minimum=0, maximum=1440)
    reasons: list[str] = []
    if not band_low < setpoint < band_high:
        reasons.append("setpoint_outside_band")
    if alarm_low >= setpoint or alarm_high <= setpoint:
        reasons.append("alarm_thresholds_inverted")
    low_margin, high_margin = alarm_low - band_low, band_high - alarm_high
    if low_margin < ALARM_MARGIN_CELSIUS:
        reasons.append("alarm_low_margin_too_small")
    if high_margin < ALARM_MARGIN_CELSIUS:
        reasons.append("alarm_high_margin_too_small")
    if delay_minutes > MAX_ALARM_DELAY_MINUTES:
        reasons.append("alarm_delay_too_long")
    return AlarmAssessment(not reasons, low_margin, high_margin,
                           reason_codes=tuple(reasons))


class QualificationOutcome(ParseableEnum):
    QUALIFIED = "qualified"
    FAILED = "failed"


@dataclass(frozen=True, kw_only=True)
class _Verdict(Reasoned):
    """Outcome plus its reason codes, shared by verdicts and records."""

    outcome: QualificationOutcome


@dataclass(frozen=True)
class QualificationVerdict(_Verdict):
    checks_passed: int
    checks_total: int
    alarm: AlarmAssessment
    season: Season
    next_due_on: date | None


def assess_qualification(stage: QualificationStage, component: ComponentType,
                         performed_on: date, checks: tuple[tuple[str, CheckResult], ...], *,
                         setpoint: Fraction, alarm_low: Fraction, alarm_high: Fraction,
                         delay_minutes: int) -> QualificationVerdict:
    """Judge one IQ/OQ/PQ protocol run; failure is a verdict, not an error.

    Unknown or duplicated items are recording errors and raise.
    Missing items, failed items, and alarm faults make the verdict
    ``failed`` with every reason listed, and no requalification date
    is granted to a failure.
    """
    protocol = PROTOCOLS[stage]
    seen: dict[str, CheckResult] = {}
    for item, result in checks:
        if item not in protocol:
            reject(f"{item!r} is not a {stage.value} protocol check", "unknown_protocol_check")
        if item in seen:
            reject(f"protocol check {item!r} recorded twice", "duplicate_protocol_check")
        seen[item] = result
    alarm = assess_alarm(component, setpoint=setpoint, alarm_low=alarm_low,
                         alarm_high=alarm_high, delay_minutes=delay_minutes)
    reasons: list[str] = []
    if len(seen) < len(protocol):
        reasons.append("protocol_checks_missing")
    if any(result is CheckResult.FAIL for result in seen.values()):
        reasons.append("protocol_check_failed")
    reasons.extend(alarm.reason_codes)
    passed = sum(1 for result in seen.values() if result is CheckResult.PASS)
    qualified = not reasons
    return QualificationVerdict(
        passed, len(protocol), alarm, season_of(performed_on),
        requalification_due(stage, performed_on) if qualified else None,
        outcome=(QualificationOutcome.QUALIFIED if qualified
                 else QualificationOutcome.FAILED),
        reason_codes=tuple(reasons))


@dataclass(frozen=True)
class Qualification(_Verdict, Noted):
    """One recorded IQ/OQ/PQ run and the verdict it earned."""

    qualification_id: str
    equipment_id: str
    component_type: ComponentType
    stage: QualificationStage
    performed_at: datetime
    season: Season
    checks_passed: int
    checks_total: int
    setpoint_celsius: Fraction
    alarm_low_celsius: Fraction
    alarm_high_celsius: Fraction
    alarm_delay_minutes: int
    alarm_valid: bool
    next_due_on: date | None
    actor: str


@dataclass(frozen=True)
class QualificationCheck:
    qualification_id: str
    item: str
    result: CheckResult


# --- Temperature mapping and excursion impact -------------------------

# Mean kinetic temperature weights warm readings exponentially, as
# degradation does: MKT = -(dH/R) / ln(mean(exp(-dH/(R*T)))) over
# kelvin temperatures, with the conventional activation energy
# dH = 83.144 kJ/mol. The exponential makes the result inherently
# approximate, so it is the one float in this module; every input and
# every other statistic stays exact, and a constant series returns
# that constant (to float precision) as a check on the formula.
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
