"""Vitals, observation schedule, and volume accounting at the bedside.

Observations are taken to a schedule -- baseline before the start,
fifteen minutes in (when most acute reactions declare), hourly
while running, and on completion -- and each set is judged against
the patient's own baseline, not a population range alone. A
temperature rise of a degree to 38C or more, a pulse climbing
twenty beats, or a systolic fall of thirty are reaction-suspect
until proven otherwise: the verdict names the code and the deltas,
never a silent "abnormal". Temperature is stored in exact tenths of
a degree so a 0.9 rise can never round into a 1.0 verdict. Volume
and rate close the episode: prescribed against infused, residual,
wastage on abandonment, and the exact mean rate against the
prescribed band.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline import validation
from veinline.administration import Episode, EpisodeStatus
from veinline.failures import reject
from veinline.records import Noted, Reasoned
from veinline.timeutil import require_aware

# Reaction-suspect thresholds against baseline (service policy).
TEMP_RISE_TENTHS = 10            # 1.0C rise ...
TEMP_FEVER_TENTHS = 380          # ... reaching at least 38.0C
PULSE_RISE_BPM = 20
PULSE_TACHYCARDIA_BPM = 120
SYSTOLIC_FALL_MMHG = 30
SYSTOLIC_HYPOTENSION_MMHG = 90
# Actual rate outside +/-25% of prescribed is named, never averaged
# away: too fast risks overload, too slow risks the duration breach.
RATE_TOLERANCE = Fraction(1, 4)
FIFTEEN_MINUTES = timedelta(minutes=15)
ONE_HOUR = timedelta(hours=1)


class VitalsPhase(validation.ParseableEnum):
    BASELINE = "baseline"
    FIFTEEN_MINUTE = "fifteen_minute"
    HOURLY = "hourly"
    COMPLETION = "completion"

    @property
    def is_singleton(self) -> bool:
        """Every phase but hourly is recorded at most once."""
        return self is not VitalsPhase.HOURLY


@dataclass(frozen=True)
class VitalsObservation(Noted):
    """One observation set; temperature in exact tenths of a degree."""

    observation_id: str
    episode_id: str
    phase: VitalsPhase
    observed_at: datetime
    temperature_tenths_c: int
    pulse_bpm: int
    systolic_mmhg: int
    diastolic_mmhg: int
    actor: str = ""

    @property
    def temperature_c(self) -> Fraction:
        return Fraction(self.temperature_tenths_c, 10)


def validate_vitals(observation: VitalsObservation) -> VitalsObservation:
    """Refuse implausible observations; return the record cleaned."""
    require_aware(observation.observed_at)
    validation.require_int_range(observation.temperature_tenths_c, "temperature_tenths_c",
                      minimum=300, maximum=450, code="administration_temperature_out_of_range")
    validation.require_int_range(observation.pulse_bpm, "pulse_bpm", minimum=20, maximum=250,
                      code="administration_pulse_out_of_range")
    validation.require_int_range(observation.systolic_mmhg, "systolic_mmhg", minimum=40,
                                 maximum=300, code="administration_systolic_out_of_range")
    validation.require_int_range(observation.diastolic_mmhg, "diastolic_mmhg", minimum=20,
                                 maximum=200, code="administration_diastolic_out_of_range")
    if observation.systolic_mmhg <= observation.diastolic_mmhg:
        reject("systolic pressure must exceed diastolic",
               "administration_blood_pressure_inverted")
    return validation.cleaned_record(observation, observation_id=validation.require_identifier,
                          episode_id=validation.require_identifier)


@dataclass(frozen=True)
class VitalsVerdict(Reasoned):
    """One observation set against baseline: deltas and suspect codes."""

    temperature_delta_tenths: int
    pulse_delta_bpm: int
    systolic_delta_mmhg: int
    diastolic_delta_mmhg: int
    reaction_suspected: bool


def assess_vitals(baseline: VitalsObservation,
                  observation: VitalsObservation) -> VitalsVerdict:
    """Judge one set against baseline; suspect thresholds are exact."""
    base, seen = validate_vitals(baseline), validate_vitals(observation)
    temp_delta = seen.temperature_tenths_c - base.temperature_tenths_c
    pulse_delta = seen.pulse_bpm - base.pulse_bpm
    systolic_delta = seen.systolic_mmhg - base.systolic_mmhg
    reasons: list[str] = []
    if temp_delta >= TEMP_RISE_TENTHS and seen.temperature_tenths_c >= TEMP_FEVER_TENTHS:
        reasons.append("administration_temperature_reaction_suspect")
    elif temp_delta >= TEMP_RISE_TENTHS:
        reasons.append("administration_temperature_rise")
    elif seen.temperature_tenths_c >= TEMP_FEVER_TENTHS > base.temperature_tenths_c:
        reasons.append("administration_new_fever")
    if pulse_delta >= PULSE_RISE_BPM:
        reasons.append("administration_pulse_rise_suspect")
    if seen.pulse_bpm >= PULSE_TACHYCARDIA_BPM > base.pulse_bpm:
        reasons.append("administration_new_tachycardia")
    if systolic_delta <= -SYSTOLIC_FALL_MMHG:
        reasons.append("administration_systolic_fall_suspect")
    if seen.systolic_mmhg <= SYSTOLIC_HYPOTENSION_MMHG < base.systolic_mmhg:
        reasons.append("administration_new_hypotension")
    suspect = any(code.endswith("_suspect") for code in reasons)
    return VitalsVerdict(
        temperature_delta_tenths=temp_delta, pulse_delta_bpm=pulse_delta,
        systolic_delta_mmhg=systolic_delta,
        diastolic_delta_mmhg=seen.diastolic_mmhg - base.diastolic_mmhg,
        reaction_suspected=suspect, reason_codes=tuple(reasons))


@dataclass(frozen=True)
class ScheduleVerdict(Reasoned):
    """Observation sets due by one moment against those recorded."""

    hourly_due: int
    hourly_recorded: int
    complete: bool


def schedule_verdict(episode: Episode, observations: tuple[VitalsObservation, ...], *,
                     at: datetime) -> ScheduleVerdict:
    """Name every due-but-missing observation set at ``at``, exactly."""
    require_aware(at)
    phases = [item.phase for item in observations]
    reasons: list[str] = []
    baseline = next((i for i in observations if i.phase is VitalsPhase.BASELINE), None)
    if baseline is None:
        reasons.append("administration_baseline_vitals_missing")
    elif episode.started_at is not None and baseline.observed_at > episode.started_at:
        reasons.append("administration_baseline_vitals_late")
    hourly_due = 0
    if episode.started_at is not None:
        end = episode.ended_at or at
        if end >= episode.started_at + FIFTEEN_MINUTES \
                and VitalsPhase.FIFTEEN_MINUTE not in phases:
            reasons.append("administration_fifteen_minute_vitals_missing")
        hourly_due = max(0, int((end - episode.started_at) // ONE_HOUR))
        if phases.count(VitalsPhase.HOURLY) < hourly_due:
            reasons.append("administration_hourly_vitals_missing")
    if episode.status.is_terminal and VitalsPhase.COMPLETION not in phases:
        reasons.append("administration_completion_vitals_missing")
    return ScheduleVerdict(hourly_due=hourly_due,
                           hourly_recorded=phases.count(VitalsPhase.HOURLY),
                           complete=not reasons, reason_codes=tuple(reasons))


def actual_rate_ml_hr(infused_ml: int, minutes: int) -> Fraction | None:
    """Exact mean rate; no elapsed infusion has no rate, not zero."""
    return Fraction(infused_ml * 60, minutes) if minutes > 0 else None


@dataclass(frozen=True)
class VolumeAccount(Reasoned):
    """Prescribed against infused, residual, and wasted, exactly."""

    prescribed_ml: int
    infused_ml: int
    residual_ml: int
    wastage_ml: int
    actual_rate_ml_hr: Fraction | None


def volume_account(episode: Episode, *, minutes: int) -> VolumeAccount:
    """Account one episode's volume and rate against prescription."""
    infused = episode.infused_volume_ml
    if infused > episode.prescribed_volume_ml:
        reject(f"infused {infused}ml exceeds prescribed "
               f"{episode.prescribed_volume_ml}ml",
               "administration_infused_exceeds_prescribed")
    residual = episode.prescribed_volume_ml - infused
    rate = actual_rate_ml_hr(infused, minutes)
    reasons: list[str] = []
    if rate is not None and infused > 0:
        prescribed = Fraction(episode.prescribed_rate_ml_hr)
        if rate > prescribed * (1 + RATE_TOLERANCE):
            reasons.append("administration_rate_above_prescribed")
        elif rate < prescribed * (1 - RATE_TOLERANCE):
            reasons.append("administration_rate_below_prescribed")
    return VolumeAccount(
        prescribed_ml=episode.prescribed_volume_ml, infused_ml=infused,
        residual_ml=residual,
        wastage_ml=residual if episode.status is EpisodeStatus.ABANDONED else 0,
        actual_rate_ml_hr=rate, reason_codes=tuple(reasons))
