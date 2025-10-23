"""Donor adverse-event surveillance: taxonomy, grading, exact rates.

Distinct from the bedside donor-reaction log (``reactions``) and from
recipient workups: this area is the haemovigilance return for harm to
the donor. Every event is classified by a closed taxonomy, graded for
severity and imputability from cited evidence by stated rules (never
typed in freehand), chased through recorded follow-up attempts, and
counted against recorded donations as exact rates per 10,000 — by
type, by collection site, and by first-time versus repeat donor — so
a rate is a ``Fraction`` an auditor can recompute, never a float.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from veinline.failures import reject
from veinline.reactions import AlternativeCause, ImputabilityLevel
from veinline.timeutil import require_aware
from veinline.validation import (
    ParseableEnum,
    cleaned_record,
    require_identifier,
    require_optional_identifier,
    require_text,
)


class DonorEventType(ParseableEnum):
    VASOVAGAL = "vasovagal"
    HAEMATOMA = "haematoma"
    NERVE_INJURY = "nerve_injury"
    ARTERIAL_PUNCTURE = "arterial_puncture"
    CITRATE_TOXICITY = "citrate_toxicity"
    ALLERGIC = "allergic"
    THROMBOPHLEBITIS = "thrombophlebitis"
    AIR_EMBOLISM = "air_embolism"
    OTHER = "other"


class DonorSeverityGrade(ParseableEnum):
    """ISBT-style donor grade 1-5; grade 3+ is the severe, exit-1 band."""

    GRADE_1 = "grade_1"  # mild: settled on site, no treatment beyond rest
    GRADE_2 = "grade_2"  # moderate: treatment, syncope, or prolonged recovery
    GRADE_3 = "grade_3"  # severe: hospitalisation or persistent deficit
    GRADE_4 = "grade_4"  # life-threatening intervention
    GRADE_5 = "grade_5"  # death

    @property
    def number(self) -> int:
        return int(self.value[-1])

    @property
    def is_severe(self) -> bool:
        return self in (DonorSeverityGrade.GRADE_3, DonorSeverityGrade.GRADE_4,
                        DonorSeverityGrade.GRADE_5)


class DonorExperience(ParseableEnum):
    FIRST_TIME = "first_time"
    REPEAT = "repeat"


@dataclass(frozen=True)
class EventDefinition:
    """One taxonomy row: where it strikes, when it can start, its chase.

    ``onset_window_minutes`` is the latest onset after needle insertion
    still compatible with the type; ``follow_up_days`` is when the
    first chase falls due for a non-severe event; ``alert_per_10000``
    is the exact rate above which a summary flags the type for review.
    Citrate toxicity only arises in apheresis, so its alert rate is
    read against apheresis donations in the guide, not all donations.
    """

    category: str  # local, systemic, or other
    onset_window_minutes: int
    follow_up_days: int
    alert_per_10000: Fraction


EVENT_DEFINITIONS: dict[DonorEventType, EventDefinition] = {
    DonorEventType.VASOVAGAL: EventDefinition("systemic", 1440, 2, Fraction(100)),
    DonorEventType.HAEMATOMA: EventDefinition("local", 10080, 7, Fraction(50)),
    DonorEventType.NERVE_INJURY: EventDefinition("local", 43200, 14, Fraction(1)),
    DonorEventType.ARTERIAL_PUNCTURE: EventDefinition("local", 1440, 3, Fraction(1, 2)),
    DonorEventType.CITRATE_TOXICITY: EventDefinition("systemic", 360, 1, Fraction(200)),
    DonorEventType.ALLERGIC: EventDefinition("systemic", 1440, 3, Fraction(10)),
    DonorEventType.THROMBOPHLEBITIS: EventDefinition("local", 20160, 7, Fraction(5)),
    DonorEventType.AIR_EMBOLISM: EventDefinition("systemic", 60, 1, Fraction(1, 10)),
    DonorEventType.OTHER: EventDefinition("other", 10080, 7, Fraction(50)),
}


def definition_for(event_type: DonorEventType) -> EventDefinition:
    return EVENT_DEFINITIONS[event_type]


# Evidence an event report may cite. Closed set: an unknown code is a
# recording error, never silently dropped from grading.
EVIDENCE_CODES = frozenset({
    "observed_on_site", "loss_of_consciousness", "fall_injury", "medical_treatment",
    "hospitalisation", "prolonged_recovery", "persistent_deficit",
    "life_threatening_intervention", "death", "imaging_confirmed",
    "nerve_conduction_abnormal", "pulsatile_flow_observed", "calcium_response",
    "symptoms_resolved_on_site", "alternative_diagnosis_confirmed",
})

# Evidence that alone proves the donation caused this type, and
# evidence that strongly supports it. Vasovagal and allergic events
# have no proving test: witnessed onset on site is their strong leg.
_DEFINITIVE_EVIDENCE: dict[DonorEventType, tuple[str, ...]] = {
    DonorEventType.NERVE_INJURY: ("nerve_conduction_abnormal",),
    DonorEventType.ARTERIAL_PUNCTURE: ("pulsatile_flow_observed", "imaging_confirmed"),
    DonorEventType.HAEMATOMA: ("imaging_confirmed",),
    DonorEventType.THROMBOPHLEBITIS: ("imaging_confirmed",),
    DonorEventType.AIR_EMBOLISM: ("imaging_confirmed",),
}
_STRONG_EVIDENCE: dict[DonorEventType, tuple[str, ...]] = {
    DonorEventType.VASOVAGAL: ("observed_on_site", "loss_of_consciousness"),
    DonorEventType.ALLERGIC: ("observed_on_site",),
    DonorEventType.CITRATE_TOXICITY: ("calcium_response", "observed_on_site"),
    DonorEventType.NERVE_INJURY: ("observed_on_site", "persistent_deficit"),
    DonorEventType.ARTERIAL_PUNCTURE: ("observed_on_site",),
    DonorEventType.HAEMATOMA: ("observed_on_site",),
}


def normalise_codes(codes: tuple[str, ...], allowed: frozenset[str],
                    noun: str) -> tuple[str, ...]:
    """Validate and de-duplicate codes against a closed set, in order."""
    seen: list[str] = []
    for code in codes:
        cleaned = code.strip().lower().replace("-", "_")
        if cleaned not in allowed:
            reject(f"unknown {noun} {code!r}", f"unknown_{noun.replace(' ', '_')}")
        if cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


def normalise_evidence(codes: tuple[str, ...]) -> tuple[str, ...]:
    return normalise_codes(codes, EVIDENCE_CODES, "evidence")


# Risk factors, each scoped to the types it can plausibly drive: a
# citrate-rate factor on a haematoma is a recording error, refused
# rather than stored as noise in the risk-factor return.
_LOCAL = frozenset(t for t, d in EVENT_DEFINITIONS.items() if d.category == "local")
_VASOVAGAL = frozenset({DonorEventType.VASOVAGAL})
_CITRATE = frozenset({DonorEventType.CITRATE_TOXICITY})
RISK_FACTOR_TYPES: dict[str, frozenset[DonorEventType]] = {
    "first_time_donation": frozenset(DonorEventType),
    "young_donor": _VASOVAGAL, "low_weight": _VASOVAGAL,
    "low_blood_volume": _VASOVAGAL, "prior_vasovagal": _VASOVAGAL,
    "anxiety": _VASOVAGAL, "fasting": _VASOVAGAL,
    "sleep_deprivation": _VASOVAGAL,
    "high_volume_collection": _VASOVAGAL | _CITRATE,
    "needle_repositioning": _LOCAL, "difficult_venepuncture": _LOCAL,
    "small_veins": _LOCAL,
    "anticoagulant_use": frozenset({DonorEventType.HAEMATOMA,
                                    DonorEventType.ARTERIAL_PUNCTURE}),
    "high_citrate_rate": _CITRATE, "low_calcium": _CITRATE,
    "long_apheresis": _CITRATE,
}
RISK_FACTORS = frozenset(RISK_FACTOR_TYPES)


def normalise_risk_factors(codes: tuple[str, ...],
                           event_type: DonorEventType) -> tuple[str, ...]:
    factors = normalise_codes(codes, RISK_FACTORS, "risk factor")
    for factor in factors:
        if event_type not in RISK_FACTOR_TYPES[factor]:
            reject(f"risk factor {factor} does not apply to {event_type.value}",
                   "risk_factor_not_applicable")
    return factors


@dataclass(frozen=True)
class DonorEventAssessment:
    severity: DonorSeverityGrade
    severity_reasons: tuple[str, ...]
    imputability: ImputabilityLevel
    imputability_reasons: tuple[str, ...]
    timing_compatible: bool


_GRADE_3_EVIDENCE = ("hospitalisation", "persistent_deficit")
_GRADE_2_EVIDENCE = ("medical_treatment", "prolonged_recovery",
                     "loss_of_consciousness", "fall_injury")


def _grade(evidence: tuple[str, ...]) -> tuple[DonorSeverityGrade, tuple[str, ...]]:
    if "death" in evidence:
        return DonorSeverityGrade.GRADE_5, ("death",)
    if "life_threatening_intervention" in evidence:
        return DonorSeverityGrade.GRADE_4, ("life_threatening_intervention",)
    severe = tuple(code for code in _GRADE_3_EVIDENCE if code in evidence)
    if severe:
        return DonorSeverityGrade.GRADE_3, severe
    moderate = tuple(code for code in _GRADE_2_EVIDENCE if code in evidence)
    if moderate:
        return DonorSeverityGrade.GRADE_2, moderate
    return DonorSeverityGrade.GRADE_1, ("symptoms_only",)


def assess_event(event_type: DonorEventType, *, onset_minutes: int,
                 evidence: tuple[str, ...],
                 alternative: AlternativeCause) -> DonorEventAssessment:
    """Exact severity and imputability from evidence, onset, rival cause.

    Severity is the worst outcome cited. Imputability follows the
    recipient-workup shape: proving evidence inside the type's onset
    window is definite (probable with a possible rival cause), strong
    evidence is probable, a confirmed alternative diagnosis or onset
    outside the window excludes or downgrades, and timing alone is
    possible. A negative onset is refused by validation, not graded.
    """
    cited = normalise_evidence(evidence)
    severity, severity_reasons = _grade(cited)
    window = definition_for(event_type).onset_window_minutes
    compatible = 0 <= onset_minutes <= window
    definitive = tuple(c for c in _DEFINITIVE_EVIDENCE.get(event_type, ()) if c in cited)
    strong = tuple(c for c in _STRONG_EVIDENCE.get(event_type, ()) if c in cited)
    confirmed_alternative = "alternative_diagnosis_confirmed" in cited
    level: ImputabilityLevel
    reasons: tuple[str, ...]
    if not compatible:
        level = ImputabilityLevel.EXCLUDED if confirmed_alternative \
            or alternative is AlternativeCause.DEFINITE else ImputabilityLevel.UNLIKELY
        reasons = ("outside_onset_window",)
    elif confirmed_alternative or alternative is AlternativeCause.DEFINITE:
        level = ImputabilityLevel.EXCLUDED if confirmed_alternative \
            else ImputabilityLevel.UNLIKELY
        reasons = ("alternative_diagnosis_confirmed",) if confirmed_alternative \
            else ("definite_alternative_cause",)
    elif definitive and alternative is AlternativeCause.POSSIBLE:
        level, reasons = ImputabilityLevel.PROBABLE, (*definitive, "possible_alternative_cause")
    elif definitive:
        level, reasons = ImputabilityLevel.DEFINITE, definitive
    elif strong and alternative is AlternativeCause.POSSIBLE:
        level, reasons = ImputabilityLevel.POSSIBLE, (*strong, "possible_alternative_cause")
    elif strong:
        level, reasons = ImputabilityLevel.PROBABLE, strong
    else:
        level, reasons = ImputabilityLevel.POSSIBLE, ("timing_compatible_only",)
    return DonorEventAssessment(severity, severity_reasons, level, reasons, compatible)


def follow_up_due_at(event_type: DonorEventType, severity: DonorSeverityGrade,
                     occurred_at: datetime) -> datetime:
    """First chase due: severe events next day, others by type policy."""
    days = 1 if severity.is_severe else definition_for(event_type).follow_up_days
    return occurred_at + timedelta(days=days)


@dataclass(frozen=True)
class DonorSafetyEvent:
    """One donor adverse event, mirroring ``donor_safety_events``.

    Severity and imputability are derived by ``assess_event`` at
    report time and stored; validation re-derives them, so a stored
    row can never carry a grade its evidence does not earn. Site and
    experience are snapshots of the donation (or of the attempted
    donation when no donation row exists), because rates by site and
    by first-time/repeat must not move when later donations land.
    """

    event_id: str
    donor_id: str
    donation_id: str | None
    event_type: DonorEventType
    severity: DonorSeverityGrade
    imputability: ImputabilityLevel
    alternative_cause: AlternativeCause
    site_name: str
    experience: DonorExperience
    occurred_at: datetime
    reported_at: datetime
    onset_minutes: int
    symptoms: str
    treatment: str
    evidence: tuple[str, ...]
    risk_factors: tuple[str, ...]
    follow_up_due_at: datetime
    actor: str
    notes: str = ""

    @property
    def is_severe(self) -> bool:
        return self.severity.is_severe


def validate_event(event: DonorSafetyEvent, *, now: datetime) -> DonorSafetyEvent:
    """Return a normalised event, refusing inconsistent records."""
    require_identifier(event.event_id, "event_id")
    require_identifier(event.donor_id, "donor_id")
    require_optional_identifier(event.donation_id, "donation_id")
    site_name = require_text(event.site_name, "site_name")
    symptoms = require_text(event.symptoms, "symptoms")
    require_text(event.actor, "actor")
    require_aware(event.occurred_at, message="occurred_at must carry a timezone")
    require_aware(event.reported_at, message="reported_at must carry a timezone")
    require_aware(event.follow_up_due_at, message="follow_up_due_at must carry a timezone")
    if event.reported_at < event.occurred_at:
        reject("reported_at cannot be before occurred_at", "reported_before_occurred")
    if event.reported_at > now:
        reject(f"reported_at {event.reported_at.isoformat()} is in the future",
               "future_reported_at")
    if event.onset_minutes < 0:
        reject("onset_minutes cannot be negative", "negative_onset_minutes")
    evidence = normalise_evidence(event.evidence)
    factors = normalise_risk_factors(event.risk_factors, event.event_type)
    if "first_time_donation" in factors \
            and event.experience is not DonorExperience.FIRST_TIME:
        reject("first_time_donation factor on a repeat donor event",
               "first_time_factor_on_repeat")
    assessed = assess_event(event.event_type, onset_minutes=event.onset_minutes,
                            evidence=evidence, alternative=event.alternative_cause)
    if assessed.severity is not event.severity:
        reject(f"severity {event.severity.value} does not match evidence "
               f"({assessed.severity.value})", "severity_evidence_mismatch")
    if assessed.imputability is not event.imputability:
        reject(f"imputability {event.imputability.value} does not match evidence "
               f"({assessed.imputability.value})", "imputability_evidence_mismatch")
    due = follow_up_due_at(event.event_type, event.severity, event.occurred_at)
    if event.follow_up_due_at != due:
        reject(f"follow_up_due_at must be {due.isoformat()} by policy",
               "follow_up_due_mismatch")
    return cleaned_record(event, event_id=require_identifier, donor_id=require_identifier,
                          donation_id=require_optional_identifier, site_name=site_name,
                          symptoms=symptoms, treatment=event.treatment.strip(),
                          evidence=evidence, risk_factors=factors,
                          actor=event.actor.strip())


class FollowUpMethod(ParseableEnum):
    PHONE = "phone"
    TEXT = "text"
    EMAIL = "email"
    LETTER = "letter"
    IN_PERSON = "in_person"


class FollowUpOutcome(ParseableEnum):
    RESOLVED = "resolved"
    IMPROVING = "improving"
    UNCHANGED = "unchanged"
    WORSENED = "worsened"
    REFERRED = "referred"
    UNREACHABLE = "unreachable"
    DECLINED = "declined"

    @property
    def completes(self) -> bool:
        """Resolved, or the donor declined further contact: chase ends."""
        return self in (FollowUpOutcome.RESOLVED, FollowUpOutcome.DECLINED)

    @property
    def needs_attention(self) -> bool:
        return self in (FollowUpOutcome.WORSENED, FollowUpOutcome.REFERRED)


@dataclass(frozen=True)
class DonorSafetyFollowUp:
    """One follow-up attempt, mirroring ``donor_safety_followups``."""

    followup_id: str
    event_id: str
    attempted_at: datetime
    method: FollowUpMethod
    outcome: FollowUpOutcome
    symptoms_resolved: bool
    next_due_at: datetime | None
    actor: str
    notes: str = ""


def validate_follow_up(follow_up: DonorSafetyFollowUp, *, event: DonorSafetyEvent,
                       now: datetime) -> DonorSafetyFollowUp:
    """Return a normalised attempt, refusing incoherent chase records.

    A completing outcome carries no next chase and only ``resolved``
    may claim symptoms resolved; every other outcome must name when
    the donor is chased again, after this attempt.
    """
    require_identifier(follow_up.followup_id, "followup_id")
    require_identifier(follow_up.event_id, "event_id")
    require_text(follow_up.actor, "actor")
    require_aware(follow_up.attempted_at, message="attempted_at must carry a timezone")
    if follow_up.event_id.strip() != event.event_id:
        reject(f"follow-up is for {follow_up.event_id}, not {event.event_id}",
               "follow_up_event_mismatch")
    if follow_up.attempted_at < event.occurred_at:
        reject("attempted_at cannot be before the event occurred",
               "follow_up_before_event")
    if follow_up.attempted_at > now:
        reject(f"attempted_at {follow_up.attempted_at.isoformat()} is in the future",
               "future_attempted_at")
    resolved = follow_up.outcome is FollowUpOutcome.RESOLVED
    if follow_up.symptoms_resolved is not resolved:
        reject("symptoms_resolved must match a resolved outcome",
               "symptoms_resolved_mismatch")
    if follow_up.outcome.completes and follow_up.next_due_at is not None:
        reject("a completing follow-up has no next chase", "next_due_on_completed")
    if not follow_up.outcome.completes:
        if follow_up.next_due_at is None:
            reject("an open follow-up must name its next chase", "next_due_required")
        require_aware(follow_up.next_due_at, message="next_due_at must carry a timezone")
        if follow_up.next_due_at <= follow_up.attempted_at:
            reject("next_due_at must be after the attempt", "next_due_not_after_attempt")
    return cleaned_record(follow_up, followup_id=require_identifier,
                          event_id=require_identifier, actor=follow_up.actor.strip())


@dataclass(frozen=True)
class FollowUpState:
    """Where one event's chase stands at a moment."""

    event_id: str
    attempts: int
    completed: bool
    completed_at: datetime | None
    due_at: datetime
    overdue: bool
    last_outcome: FollowUpOutcome | None


def follow_up_state(event: DonorSafetyEvent,
                    attempts: tuple[DonorSafetyFollowUp, ...],
                    *, now: datetime) -> FollowUpState:
    """Derive completion and overdue from the attempt history.

    Completion is the first completing attempt; attempts recorded
    after it (the store refuses them) would not move it. An open
    event is overdue once its current chase date — the policy due
    date, then each attempt's ``next_due_at`` — has passed.
    """
    ordered = tuple(sorted(attempts, key=lambda a: (a.attempted_at, a.followup_id)))
    completing = next((a for a in ordered if a.outcome.completes), None)
    due_at = event.follow_up_due_at
    for attempt in ordered:
        if attempt.next_due_at is not None:
            due_at = attempt.next_due_at
    return FollowUpState(event_id=event.event_id, attempts=len(ordered),
                         completed=completing is not None,
                         completed_at=completing.attempted_at if completing else None,
                         due_at=due_at,
                         overdue=completing is None and now > due_at,
                         last_outcome=ordered[-1].outcome if ordered else None)


def rate_per_10000(events: int, donations: int) -> Fraction | None:
    """Exact events per 10,000 donations; ``None`` with no denominator.

    A zero denominator is reported as no rate, never as zero: a site
    with events but no recorded donations has a recording gap to fix,
    not a perfect safety record.
    """
    if events < 0 or donations < 0:
        reject("event and donation counts cannot be negative", "negative_count")
    return Fraction(events * 10000, donations) if donations else None


@dataclass(frozen=True)
class RateCell:
    """Events over donations for one slice, with its exact rate."""

    key: str
    events: int
    severe_events: int
    donations: int
    rate: Fraction | None


def rate_cells(events: tuple[DonorSafetyEvent, ...], denominators: Mapping[str, int],
               key_of: Callable[[DonorSafetyEvent], str]) -> tuple[RateCell, ...]:
    """Slice events by ``key_of`` against per-key donation denominators.

    Every denominator key appears even with no events, and every
    event key appears even with no denominator (rate ``None``), so a
    slice can never vanish from the return by being empty on one side.
    """
    grouped: dict[str, list[DonorSafetyEvent]] = {key: [] for key in denominators}
    for event in events:
        grouped.setdefault(key_of(event), []).append(event)
    cells = []
    for key in sorted(grouped):
        slice_events = grouped[key]
        donations = denominators.get(key, 0)
        cells.append(RateCell(key=key, events=len(slice_events),
                              severe_events=sum(1 for e in slice_events if e.is_severe),
                              donations=donations,
                              rate=rate_per_10000(len(slice_events), donations)))
    return tuple(cells)


def rates_by_type(events: tuple[DonorSafetyEvent, ...],
                  donations: int) -> tuple[RateCell, ...]:
    """Per-type rates over all donations, taxonomy order, zeros kept."""
    denominators = {t.value: donations for t in DonorEventType}
    cells = rate_cells(events, denominators, lambda e: e.event_type.value)
    order = {t.value: index for index, t in enumerate(DonorEventType)}
    return tuple(sorted(cells, key=lambda cell: order[cell.key]))


def rates_by_site(events: tuple[DonorSafetyEvent, ...],
                  donations_by_site: Mapping[str, int]) -> tuple[RateCell, ...]:
    return rate_cells(events, donations_by_site, lambda e: e.site_name)


def rates_by_experience(events: tuple[DonorSafetyEvent, ...],
                        donations_by_experience: Mapping[str, int]) -> tuple[RateCell, ...]:
    denominators = {x.value: donations_by_experience.get(x.value, 0)
                    for x in DonorExperience}
    return rate_cells(events, denominators, lambda e: e.experience.value)


def alert_types(cells: tuple[RateCell, ...]) -> tuple[str, ...]:
    """Types whose exact rate exceeds the taxonomy alert threshold."""
    flagged = []
    for cell in cells:
        threshold = definition_for(DonorEventType.parse(cell.key)).alert_per_10000
        if cell.rate is not None and cell.rate > threshold:
            flagged.append(cell.key)
    return tuple(flagged)


@dataclass(frozen=True)
class RiskFactorCell:
    """How often one factor was cited, overall and among severe events."""

    factor: str
    events: int
    severe_events: int
    share_of_events: Fraction | None
    share_of_severe: Fraction | None


def risk_factor_cells(events: tuple[DonorSafetyEvent, ...]) -> tuple[RiskFactorCell, ...]:
    """Cited-factor shares; donations carry no factors, so no rates.

    Shares are exact fractions of events (and of severe events), the
    honest denominator available: a factor on half the severe events
    is a prevention target even though its per-donation rate is not
    measurable from this record.
    """
    severe_total = sum(1 for event in events if event.is_severe)
    cells = []
    for factor in sorted(RISK_FACTORS):
        cited = [event for event in events if factor in event.risk_factors]
        if not cited:
            continue
        severe = sum(1 for event in cited if event.is_severe)
        cells.append(RiskFactorCell(
            factor=factor, events=len(cited), severe_events=severe,
            share_of_events=Fraction(len(cited), len(events)) if events else None,
            share_of_severe=Fraction(severe, severe_total) if severe_total else None))
    return tuple(sorted(cells, key=lambda cell: (-cell.events, cell.factor)))


@dataclass(frozen=True)
class FollowUpCompletion:
    """Chase completion over events whose first chase has fallen due."""

    due_events: int
    completed: int
    completed_on_time: int
    overdue: int
    completion: Fraction | None
    on_time: Fraction | None
    mean_days_to_complete: Fraction | None


def follow_up_completion(pairs: tuple[tuple[DonorSafetyEvent, FollowUpState], ...],
                         *, now: datetime) -> FollowUpCompletion:
    """Exact completion, on-time share, and mean days to completion.

    An event enters the denominator when its policy chase date has
    passed or it already completed early; on time means completed by
    that policy date, however many attempts it took. Mean days is
    exact seconds over 86,400, never a rounded float.
    """
    due = [(event, state) for event, state in pairs
           if state.completed or event.follow_up_due_at <= now]
    completed = [(event, state) for event, state in due if state.completed]
    on_time = sum(1 for event, state in completed
                  if state.completed_at is not None
                  and state.completed_at <= event.follow_up_due_at)
    mean_days = None
    if completed:
        seconds = sum(int((state.completed_at - event.occurred_at).total_seconds())
                      for event, state in completed if state.completed_at is not None)
        mean_days = Fraction(seconds, 86400 * len(completed))
    return FollowUpCompletion(
        due_events=len(due), completed=len(completed), completed_on_time=on_time,
        overdue=sum(1 for _, state in due if state.overdue),
        completion=Fraction(len(completed), len(due)) if due else None,
        on_time=Fraction(on_time, len(completed)) if completed else None,
        mean_days_to_complete=mean_days)


@dataclass(frozen=True)
class PeriodRate:
    """One period's events, donations, and exact rate, for trending."""

    label: str
    events: int
    donations: int
    rate: Fraction | None


def period_rate(label: str, events: int, donations: int) -> PeriodRate:
    return PeriodRate(label, events, donations, rate_per_10000(events, donations))


@dataclass(frozen=True)
class TrendAssessment:
    """Exact least-squares trend of period rates, with its verdict."""

    periods: tuple[PeriodRate, ...]
    slope_per_period: Fraction | None
    mean_rate: Fraction | None
    relative_slope: Fraction | None
    verdict: str  # rising, falling, stable, or insufficient_data


# A trend is called only when the exact slope moves the rate by at
# least a quarter of its mean per period; smaller drift is stable,
# however consistent, so noise never pages the safety team.
TREND_RELATIVE_SLOPE = Fraction(1, 4)


def assess_trend(periods: tuple[PeriodRate, ...]) -> TrendAssessment:
    """Least-squares slope over usable periods, all in ``Fraction``.

    Periods with no denominator are dropped from the fit (their rate
    is unknown, not zero) but kept in the returned series. Fewer
    than two usable periods, or a zero mean with a zero slope, is
    reported plainly instead of dividing by nothing.
    """
    usable = [(index, p.rate) for index, p in enumerate(periods) if p.rate is not None]
    if len(usable) in (0, 1):
        return TrendAssessment(periods, None, None, None, "insufficient_data")
    count = len(usable)
    mean_x = Fraction(sum(index for index, _ in usable), count)
    mean_y: Fraction = sum((rate for _, rate in usable if rate is not None), Fraction(0)) / count
    spread = sum(((Fraction(index) - mean_x) ** 2 for index, _ in usable), Fraction(0))
    covariance = sum(((Fraction(index) - mean_x) * (rate - mean_y)
                      for index, rate in usable if rate is not None), Fraction(0))
    slope = covariance / spread
    if mean_y == 0:
        verdict = "stable" if slope == 0 else "rising"
        return TrendAssessment(periods, slope, mean_y, None, verdict)
    relative = slope / mean_y
    if relative >= TREND_RELATIVE_SLOPE:
        verdict = "rising"
    elif relative <= -TREND_RELATIVE_SLOPE:
        verdict = "falling"
    else:
        verdict = "stable"
    return TrendAssessment(periods, slope, mean_y, relative, verdict)


@dataclass(frozen=True)
class PeriodComparison:
    """Current period against the prior one: ratio, gap, and signal."""

    current: PeriodRate
    prior: PeriodRate
    ratio: Fraction | None
    difference_per_10000: Fraction | None
    signal: bool


# A period-on-period signal needs both a half-again rate and at
# least five current events, so one extra event in a quiet month
# cannot masquerade as a doubling of harm.
SIGNAL_RATIO = Fraction(3, 2)
SIGNAL_MIN_EVENTS = 5


def compare_periods(current: PeriodRate, prior: PeriodRate) -> PeriodComparison:
    ratio = None
    difference = None
    if current.rate is not None and prior.rate is not None:
        difference = current.rate - prior.rate
        ratio = current.rate / prior.rate if prior.rate else None
    signal = bool(ratio is not None and ratio >= SIGNAL_RATIO
                  and current.events >= SIGNAL_MIN_EVENTS)
    return PeriodComparison(current, prior, ratio, difference, signal)
