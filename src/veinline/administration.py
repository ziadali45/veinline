"""Bedside transfusion administration: check, infuse, account.

The last metre of the vein-to-vein chain is where a wrong unit
actually reaches a patient, so the bedside rules are recorded, not
assumed. Two different people check the unit label against the
patient identity before anything starts; a mismatch is a typed
refusal, never a warning someone can click past. Consent and the
indication are on the prescription before the unit is spiked. Once
running, the clock that matters is wall time from the start: red
cells finish within four hours of spiking however long the pauses,
because bacterial risk grows with the unit at room temperature, not
with the volume infused. Interruptions pause the infusion clock but
never the maximum-duration clock, and both are reported exactly.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from veinline import validation
from veinline.blood import ComponentType
from veinline.failures import block, reject
from veinline.records import Noted, Reasoned
from veinline.timeutil import elapsed_minutes, require_aware

# Maximum wall minutes from start to finish per component, pauses
# included. Cellular and plasma units get the standard four hours;
# platelets and cryoprecipitate are infused briskly once spiked.
MAX_DURATION_MINUTES: dict[ComponentType, int] = {
    ComponentType.WHOLE_BLOOD: 240, ComponentType.RED_CELLS: 240,
    ComponentType.PLASMA: 240, ComponentType.PLATELETS: 60,
    ComponentType.CRYOPRECIPITATE: 60,
}
MIN_VOLUME_ML, MAX_VOLUME_ML = 5, 1500
MIN_RATE_ML_HR, MAX_RATE_ML_HR = 5, 1000
class EpisodeStatus(validation.ParseableEnum):
    PLANNED = "planned"
    CHECKING = "checking"
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    ABANDONED = "abandoned"

    @property
    def is_terminal(self) -> bool:
        return self in {EpisodeStatus.COMPLETED, EpisodeStatus.ABANDONED}


TRANSITIONS: dict[EpisodeStatus, frozenset[EpisodeStatus]] = {
    EpisodeStatus.PLANNED: frozenset({EpisodeStatus.CHECKING, EpisodeStatus.ABANDONED}),
    EpisodeStatus.CHECKING: frozenset({EpisodeStatus.RUNNING, EpisodeStatus.ABANDONED}),
    EpisodeStatus.RUNNING: frozenset(
        {EpisodeStatus.INTERRUPTED, EpisodeStatus.COMPLETED, EpisodeStatus.ABANDONED}),
    EpisodeStatus.INTERRUPTED: frozenset({EpisodeStatus.RUNNING, EpisodeStatus.ABANDONED}),
    EpisodeStatus.COMPLETED: frozenset(),
    EpisodeStatus.ABANDONED: frozenset(),
}


class EventKind(validation.ParseableEnum):
    STARTED = "started"
    INTERRUPTED = "interrupted"
    RESUMED = "resumed"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class WastageReason(validation.ParseableEnum):
    REACTION_SUSPECTED = "reaction_suspected"
    PATIENT_DETERIORATION = "patient_deterioration"
    UNIT_DEFECT = "unit_defect"
    MAX_DURATION_EXCEEDED = "max_duration_exceeded"
    CLINICAL_DECISION = "clinical_decision"
    IDENTITY_MISMATCH = "identity_mismatch"


@dataclass(frozen=True)
class Episode(Noted):
    """One prescribed unit for one patient, and where it stands."""

    episode_id: str
    patient_ref: str
    unit_id: str
    component_type: ComponentType
    indication: str
    prescribed_volume_ml: int
    prescribed_rate_ml_hr: int
    consent_confirmed: bool
    planned_at: datetime
    status: EpisodeStatus = EpisodeStatus.PLANNED
    started_at: datetime | None = None
    ended_at: datetime | None = None
    infused_volume_ml: int = 0
    wastage_reason: str = ""
    actor: str = ""


def validate_episode(episode: Episode) -> Episode:
    """Refuse an unprescribable episode; return it cleaned."""
    require_aware(episode.planned_at)
    if not episode.consent_confirmed:
        reject("transfusion consent is not confirmed for this episode",
               "administration_consent_not_confirmed")
    validation.require_int_range(episode.prescribed_volume_ml, "prescribed_volume_ml",
                      minimum=MIN_VOLUME_ML, maximum=MAX_VOLUME_ML,
                      code="administration_volume_out_of_range")
    validation.require_int_range(episode.prescribed_rate_ml_hr, "prescribed_rate_ml_hr",
                      minimum=MIN_RATE_ML_HR, maximum=MAX_RATE_ML_HR,
                      code="administration_rate_out_of_range")
    implied = Fraction(episode.prescribed_volume_ml * 60, episode.prescribed_rate_ml_hr)
    if implied > MAX_DURATION_MINUTES[episode.component_type]:
        reject(f"prescribed rate needs {implied} minutes, beyond the "
               f"{MAX_DURATION_MINUTES[episode.component_type]}-minute maximum for "
               f"{episode.component_type.value}", "administration_prescribed_rate_too_slow")
    return validation.cleaned_record(
        episode, episode_id=validation.require_identifier,
        patient_ref=validation.require_identifier, unit_id=validation.require_identifier,
        indication=validation.require_text)


@dataclass(frozen=True)
class BedsideCheck(Noted):
    """The two-person identity check at the bedside, as recorded."""

    check_id: str
    episode_id: str
    checker_one: str
    checker_two: str
    unit_match: bool
    patient_match: bool
    checked_at: datetime
    actor: str = ""


@dataclass(frozen=True)
class CheckVerdict(Reasoned):
    """Whether the bedside check permits a start, and why not."""

    passed: bool


def assess_check(check: BedsideCheck) -> CheckVerdict:
    """Judge one bedside check; every failure is a named code."""
    require_aware(check.checked_at)
    cleaned = validation.cleaned_record(check, check_id=validation.require_identifier,
                             episode_id=validation.require_identifier,
                             checker_one=validation.require_identifier,
                             checker_two=validation.require_identifier)
    reasons: list[str] = []
    if cleaned.checker_one == cleaned.checker_two:
        reasons.append("administration_checkers_not_distinct")
    if not cleaned.unit_match:
        reasons.append("administration_unit_identity_mismatch")
    if not cleaned.patient_match:
        reasons.append("administration_patient_identity_mismatch")
    return CheckVerdict(passed=not reasons, reason_codes=tuple(reasons))


@dataclass(frozen=True)
class AdministrationEvent(Noted):
    """One start, pause, resume, or end, with volume so far."""

    event_id: str
    episode_id: str
    kind: EventKind
    occurred_at: datetime
    infused_volume_ml: int = 0
    reason: str = ""
    actor: str = ""


def moved(episode: Episode, target: EpisodeStatus, **changes: object) -> Episode:
    """``episode`` in ``target`` status, refused if the table forbids it."""
    validation.ensure_transition(episode.status, target, TRANSITIONS, entity="administration")
    return replace(episode, status=target, **changes)  # type: ignore[arg-type]


def require_startable(episode: Episode, verdict: CheckVerdict | None) -> None:
    """Block a start the bedside check has not cleared, by exact code."""
    if episode.status is not EpisodeStatus.CHECKING:
        block(f"episode is {episode.status.value}, not checking",
              "invalid_administration_transition")
    if verdict is None:
        block("no bedside check recorded", "administration_check_missing")
    if not verdict.passed:
        block("bedside check did not pass: " + ", ".join(verdict.reason_codes),
              verdict.reason_codes[0])


def infusion_minutes(events: tuple[AdministrationEvent, ...], *,
                     at: datetime | None = None) -> int:
    """Minutes actually infusing, interruptions excluded, exactly.

    Events must be chronological; a still-open interval counts only
    when ``at`` names the moment to measure to.
    """
    total, opened = 0, None
    previous: datetime | None = None
    for event in events:
        require_aware(event.occurred_at)
        if previous is not None and event.occurred_at < previous:
            reject("administration events are out of chronological order",
                   "administration_event_out_of_order")
        previous = event.occurred_at
        if event.kind in {EventKind.STARTED, EventKind.RESUMED}:
            opened = event.occurred_at
        elif opened is not None:
            total += elapsed_minutes(opened, event.occurred_at)
            opened = None
    if opened is not None and at is not None:
        total += elapsed_minutes(opened, require_aware(at))
    return total


@dataclass(frozen=True)
class DurationVerdict(Reasoned):
    """Both clocks against the component maximum, at one moment."""

    infusion_minutes: int
    wall_minutes: int
    max_minutes: int
    remaining_minutes: int
    breached: bool


def duration_verdict(episode: Episode, events: tuple[AdministrationEvent, ...], *,
                     at: datetime) -> DurationVerdict:
    """Judge duration at ``at``; the wall clock decides the breach."""
    require_aware(at)
    maximum = MAX_DURATION_MINUTES[episode.component_type]
    if episode.started_at is None:
        return DurationVerdict(infusion_minutes=0, wall_minutes=0, max_minutes=maximum,
                               remaining_minutes=maximum, breached=False, reason_codes=())
    end = episode.ended_at or at
    wall = elapsed_minutes(episode.started_at, end)
    breached = wall > maximum
    return DurationVerdict(
        infusion_minutes=infusion_minutes(events, at=end), wall_minutes=wall,
        max_minutes=maximum, remaining_minutes=max(0, maximum - wall), breached=breached,
        reason_codes=("administration_max_duration_exceeded",) if breached else ())


