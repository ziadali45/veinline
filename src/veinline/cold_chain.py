"""Cold-chain storage bands, alarms, and qualification.

Excursion assessment and thermal mapping live in
veinline.cold_chain_excursion and are re-exported here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction

from veinline.blood import ComponentType
from veinline.cold_chain_excursion import (
    DEGREE_HOUR_BUDGETS,
    HARD_DEVIATION_CELSIUS,
    MIN_MAPPING_PROBES,
    MIN_MAPPING_READINGS,
    ExcursionAssessment,
    ExcursionDisposition,
    MappingAssessment,
    MappingProbe,
    MappingStudy,
    ProbeSeries,
    ProbeStats,
    QualificationOutcome,
    _Verdict,
    assess_excursion,
    assess_mapping,
    band_for,
    exact_celsius,
    mean_kinetic_temperature,
)
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.validation import (
    ParseableEnum,
    require_int_range,
)

__all__ = [
    "ALARM_MARGIN_CELSIUS",
    "DEGREE_HOUR_BUDGETS",
    "HARD_DEVIATION_CELSIUS",
    "MAX_ALARM_DELAY_MINUTES",
    "MIN_MAPPING_PROBES",
    "MIN_MAPPING_READINGS",
    "ExcursionAssessment",
    "ExcursionDisposition",
    "MappingAssessment",
    "MappingProbe",
    "MappingStudy",
    "ProbeSeries",
    "ProbeStats",
    "QualificationOutcome",
    "assess_excursion",
    "assess_mapping",
    "band_for",
    "exact_celsius",
    "mean_kinetic_temperature",
]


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


