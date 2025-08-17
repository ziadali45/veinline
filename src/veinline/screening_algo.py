"""Donor infectious screening algorithm: panel, states, release.

Panel-level algorithm above per-test recording in ``veinline.testing``:
mandatory markers, the repeat-reactive rule (initially reactive is
repeated in duplicate; both non-reactive resolves, either reactive is
repeat-reactive), each marker's discriminatory/confirmatory pathway,
and release/hold/discard for the donation. A repeat-reactive donation
is discarded whatever confirmation says about the donor; only an
all-clear panel releases, anything pending/invalid/missing holds.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.validation import ParseableEnum, require_identifier

REPEAT_COUNT = 2  # duplicate repeats after an initially reactive result
MIN_POOL_SIZE = 2
SUBPOOL_SIZE = 6  # largest minipool split in one deconvolution stage
DAYS_PER_YEAR = 365  # donor-year the window-risk formula annualises over
INCIDENCE_BASE = 100_000  # donor-years incidence is quoted per


class Marker(ParseableEnum):
    """One screening marker; NAT markers are tested in minipools."""

    HBSAG = "hbsag"
    ANTI_HBC = "anti_hbc"
    ANTI_HCV = "anti_hcv"
    HIV_AG_AB = "hiv_ag_ab"
    SYPHILIS = "syphilis"
    NAT_HBV = "nat_hbv"
    NAT_HCV = "nat_hcv"
    NAT_HIV = "nat_hiv"

    @property
    def spec(self) -> MarkerSpec:
        return MARKER_SPECS[self]


class AssayKind(ParseableEnum):
    SEROLOGY = "serology"
    NAT = "nat"


@dataclass(frozen=True)
class MarkerSpec:
    """Policy facts: agent, adopted window days, confirmation route.

    ``pool_size`` is 1 for individual serology, the minipool size for
    NAT. Policy constants in code, never read from configuration.
    """

    label: str
    agent: str
    assay: AssayKind
    window_days: int
    confirmatory: str
    pool_size: int


def _sero(label: str, agent: str, window: int, confirmatory: str) -> MarkerSpec:
    return MarkerSpec(label, agent, AssayKind.SEROLOGY, window, confirmatory, 1)


def _nat(agent: str, window: int) -> MarkerSpec:
    label = f"{agent.upper()} NAT (minipool)"
    return MarkerSpec(label, agent, AssayKind.NAT, window,
                      "individual_discriminatory_nat", 16)


MARKER_SPECS: dict[Marker, MarkerSpec] = {
    Marker.HBSAG: _sero("HBsAg", "hbv", 38, "hbsag_neutralisation"),
    Marker.ANTI_HBC: _sero("anti-HBc", "hbv", 40, "hbv_dna_discriminatory"),
    Marker.ANTI_HCV: _sero("anti-HCV", "hcv", 66, "hcv_rna_discriminatory"),
    Marker.HIV_AG_AB: _sero("HIV Ag/Ab", "hiv", 15, "hiv_differentiation_immunoassay"),
    Marker.SYPHILIS: _sero("syphilis treponemal", "syphilis", 30,
                           "treponemal_particle_agglutination"),
    Marker.NAT_HBV: _nat("hbv", 20),
    Marker.NAT_HCV: _nat("hcv", 7),
    Marker.NAT_HIV: _nat("hiv", 9),
}

PANEL: tuple[Marker, ...] = tuple(Marker)  # mandatory, serology then NAT
AGENTS: tuple[str, ...] = ("hbv", "hcv", "hiv", "syphilis")


class Outcome(ParseableEnum):
    """One screening assay outcome; repeats record valid outcomes only."""

    NONREACTIVE = "nonreactive"
    REACTIVE = "reactive"
    INVALID = "invalid"


class ConfirmatoryOutcome(ParseableEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    INDETERMINATE = "indeterminate"
    INVALID = "invalid"


class MarkerState(ParseableEnum):
    NONREACTIVE = "nonreactive"
    INITIALLY_REACTIVE_RESOLVED = "initially_reactive_resolved"
    AWAITING_REPEAT = "awaiting_repeat"
    INVALID_RETEST = "invalid_retest"
    AWAITING_CONFIRMATORY = "awaiting_confirmatory"
    CONFIRMED_POSITIVE = "confirmed_positive"
    CONFIRMED_NEGATIVE = "confirmed_negative"
    CONFIRMATORY_INDETERMINATE = "confirmatory_indeterminate"
    CONFIRMATORY_INVALID = "confirmatory_invalid"


class Disposition(ParseableEnum):
    """What a marker means for the donation, not for the donor."""

    CLEAR = "clear"
    HELD = "held"
    DISCARD = "discard"


@dataclass(frozen=True)
class MarkerResult:
    """Recorded outcomes for one marker, in algorithm order."""

    marker: Marker
    initial: Outcome
    repeats: tuple[Outcome, ...] = ()
    confirmatory: ConfirmatoryOutcome | None = None

    @property
    def repeat_reactive(self) -> bool:
        """Either duplicate repeat reactive, once both are recorded."""
        return (self.initial is Outcome.REACTIVE and len(self.repeats) == REPEAT_COUNT
                and Outcome.REACTIVE in self.repeats)


@dataclass(frozen=True)
class MarkerAssessment:
    marker: Marker
    state: MarkerState
    disposition: Disposition
    next_step: str
    repeat_reactive: bool = False

    @property
    def confirmed_positive(self) -> bool:
        return self.state is MarkerState.CONFIRMED_POSITIVE


def _sequence(result: MarkerResult, detail: str) -> None:
    reject(f"{result.marker.value}: {detail}", "invalid_screening_sequence")


def assess_marker(result: MarkerResult) -> MarkerAssessment:
    """Judge one marker; impossible sequences are refused, not read
    leniently -- a history the algorithm cannot produce is an error."""
    marker, initial, repeats = result.marker, result.initial, result.repeats
    if len(repeats) > REPEAT_COUNT:
        _sequence(result, f"{len(repeats)} repeats recorded, duplicate means {REPEAT_COUNT}")
    if Outcome.INVALID in repeats:
        _sequence(result, "invalid repeats are rerun, not recorded as a duplicate")
    if initial is not Outcome.REACTIVE and (repeats or result.confirmatory is not None):
        _sequence(result, f"{initial.value} initial takes no repeats or confirmatory")
    if initial is Outcome.INVALID:
        return MarkerAssessment(marker, MarkerState.INVALID_RETEST, Disposition.HELD,
                                "repeat_initial")
    if initial is Outcome.NONREACTIVE:
        return MarkerAssessment(marker, MarkerState.NONREACTIVE, Disposition.CLEAR, "none")
    if len(repeats) < REPEAT_COUNT:
        if result.confirmatory is not None:
            _sequence(result, "confirmatory before the duplicate repeats complete")
        return MarkerAssessment(marker, MarkerState.AWAITING_REPEAT, Disposition.HELD,
                                f"repeat_{len(repeats) + 1}_of_{REPEAT_COUNT}")
    if not result.repeat_reactive:
        if result.confirmatory is not None:
            _sequence(result, "both repeats non-reactive resolves without confirmatory")
        return MarkerAssessment(marker, MarkerState.INITIALLY_REACTIVE_RESOLVED,
                                Disposition.CLEAR, "none")
    return _confirm(marker, result.confirmatory)


def _confirm(marker: Marker, outcome: ConfirmatoryOutcome | None) -> MarkerAssessment:
    """Repeat-reactive pathway: donation discarded, donor pathway open."""
    pathway = marker.spec.confirmatory
    states = {
        None: (MarkerState.AWAITING_CONFIRMATORY, pathway),
        ConfirmatoryOutcome.POSITIVE: (MarkerState.CONFIRMED_POSITIVE, "donor_deferral"),
        ConfirmatoryOutcome.NEGATIVE: (MarkerState.CONFIRMED_NEGATIVE,
                                       "donor_reinstatement_review"),
        ConfirmatoryOutcome.INDETERMINATE: (MarkerState.CONFIRMATORY_INDETERMINATE,
                                            "follow_up_sample"),
        ConfirmatoryOutcome.INVALID: (MarkerState.CONFIRMATORY_INVALID,
                                      f"repeat_{pathway}"),
    }
    state, next_step = states[outcome]
    return MarkerAssessment(marker, state, Disposition.DISCARD, next_step,
                            repeat_reactive=True)


class ReleaseDecision(ParseableEnum):
    RELEASE = "release"
    HOLD = "hold"
    DISCARD = "discard"


@dataclass(frozen=True)
class PanelAssessment:
    """Whole-panel judgement: per-marker states plus the decision."""

    assessments: tuple[MarkerAssessment, ...]
    missing: tuple[Marker, ...]
    decision: ReleaseDecision

    def markers(self, disposition: Disposition) -> tuple[Marker, ...]:
        return tuple(a.marker for a in self.assessments
                     if a.disposition is disposition)

    @property
    def reasons(self) -> tuple[str, ...]:
        """Why not a plain release, marker by marker, panel order."""
        held = tuple(f"{a.marker.value}:{a.state.value}" for a in self.assessments
                     if a.disposition is not Disposition.CLEAR)
        return held + tuple(f"{m.value}:missing" for m in self.missing)

    @property
    def next_steps(self) -> tuple[str, ...]:
        steps = tuple(f"{a.marker.value}:{a.next_step}" for a in self.assessments
                      if a.next_step != "none")
        return steps + tuple(f"{m.value}:test_marker" for m in self.missing)


def evaluate_panel(results: tuple[MarkerResult, ...]) -> PanelAssessment:
    """Release only when every panel marker is clear.

    Discard outranks hold: a repeat-reactive marker discards the
    donation even while another marker is still pending, because no
    later result can un-discard it. Missing markers hold, never pass
    silently -- an untested marker is not a non-reactive one.
    """
    seen = [result.marker for result in results]
    if len(set(seen)) != len(seen):
        reject("panel carries a marker twice", "duplicate_screening_marker")
    by_marker = {result.marker: result for result in results}
    assessments = tuple(assess_marker(by_marker[m]) for m in PANEL if m in by_marker)
    missing = tuple(m for m in PANEL if m not in by_marker)
    dispositions = {a.disposition for a in assessments}
    if Disposition.DISCARD in dispositions:
        decision = ReleaseDecision.DISCARD
    elif missing or Disposition.HELD in dispositions:
        decision = ReleaseDecision.HOLD
    else:
        decision = ReleaseDecision.RELEASE
    return PanelAssessment(assessments, missing, decision)


def confirmatory_pathway(assessment: MarkerAssessment) -> tuple[str, ...]:
    """Ordered donor-side steps from a repeat-reactive marker's state.

    The donation is already discarded; these steps settle the donor:
    discriminatory/confirmatory testing, then deferral and lookback
    on a confirmed positive, reinstatement review on a confirmed
    negative, a follow-up sample while indeterminate.
    """
    pathway = assessment.marker.spec.confirmatory
    routes: dict[MarkerState, tuple[str, ...]] = {
        MarkerState.AWAITING_CONFIRMATORY: (pathway, "donor_notification"),
        MarkerState.CONFIRMED_POSITIVE: ("donor_deferral", "lookback_review",
                                         "partner_notification_review"),
        MarkerState.CONFIRMED_NEGATIVE: ("donor_reinstatement_review",),
        MarkerState.CONFIRMATORY_INDETERMINATE: ("follow_up_sample", pathway),
        MarkerState.CONFIRMATORY_INVALID: (f"repeat_{pathway}",),
    }
    if assessment.state not in routes:
        reject(f"{assessment.marker.value} is {assessment.state.value},"
               " not on a confirmatory pathway", "no_confirmatory_pathway")
    return routes[assessment.state]


def _incidence(value: int | Fraction, agent: str) -> Fraction:
    """Incidence per 100,000 donor-years, exact and non-negative."""
    rate = Fraction(value)
    if rate < 0 or rate > INCIDENCE_BASE:
        reject(f"{agent} incidence {value} outside 0..100000 per 100k donor-years",
               "incidence_out_of_range")
    return rate


def residual_risk(marker: Marker, incidence_per_100k: int | Fraction) -> Fraction:
    """Window-period residual risk for one marker, exact.

    Incidence-window model: risk per donation is incidence (per
    donor-year) times the window as a fraction of a year. Incidence
    arrives per 100,000 donor-years, hence the denominator.
    """
    rate = _incidence(incidence_per_100k, marker.spec.agent)
    return rate * marker.spec.window_days / (DAYS_PER_YEAR * INCIDENCE_BASE)


def agent_window(agent: str) -> int:
    """Shortest window covering an agent: the panel's effective one.

    Markers for one agent overlap (HBsAg, anti-HBc, HBV NAT), so the
    panel risk uses the earliest-detecting marker per agent rather
    than summing markers and double-counting the same infection.
    """
    windows = [m.spec.window_days for m in PANEL if m.spec.agent == agent]
    if not windows:
        reject(f"unknown agent {agent!r}; expected one of {', '.join(AGENTS)}",
               "unknown_agent")
    return min(windows)


def agent_residual_risks(
        incidences: Mapping[str, int | Fraction]) -> dict[str, Fraction]:
    """Per-agent residual risk; every agent's incidence is required."""
    unknown = sorted(set(incidences) - set(AGENTS))
    if unknown:
        reject(f"unknown agent {unknown[0]!r}", "unknown_agent")
    absent = [agent for agent in AGENTS if agent not in incidences]
    if absent:
        reject(f"incidence missing for {', '.join(absent)}", "missing_incidence")
    return {agent: _incidence(incidences[agent], agent) * agent_window(agent)
            / (DAYS_PER_YEAR * INCIDENCE_BASE) for agent in AGENTS}


def panel_residual_risk(incidences: Mapping[str, int | Fraction]) -> Fraction:
    """Combined window-period risk across agents, exact sum."""
    return sum(agent_residual_risks(incidences).values(), Fraction(0))


@dataclass(frozen=True)
class PoolStep:
    """One stage of minipool deconvolution and who it covers."""

    kind: str
    members: tuple[str, ...]


def _pool_members(marker: Marker, members: tuple[str, ...]) -> tuple[str, ...]:
    if marker.spec.assay is not AssayKind.NAT:
        reject(f"{marker.value} is tested individually, not pooled",
               "pool_marker_not_nat")
    cleaned = tuple(require_identifier(member, "pool_member") for member in members)
    if len(set(cleaned)) != len(cleaned):
        reject("pool carries a donation twice", "duplicate_pool_member")
    if not MIN_POOL_SIZE <= len(cleaned) <= marker.spec.pool_size:
        reject(f"pool of {len(cleaned)} outside {MIN_POOL_SIZE}..{marker.spec.pool_size}"
               f" for {marker.value}", "pool_size_out_of_range")
    return cleaned


def deconvolution_steps(marker: Marker,
                        members: tuple[str, ...]) -> tuple[PoolStep, ...]:
    """Resolution plan for a reactive minipool, stage by stage.

    A reactive pool is split into subpools of at most ``SUBPOOL_SIZE``
    (skipped when the pool is already that small); members of a
    reactive subpool then get individual discriminatory NAT. The
    individual step lists every member because which subpool reacts
    is not known until the subpool stage runs.
    """
    cleaned = _pool_members(marker, members)
    steps = [PoolStep("pool", cleaned)]
    if len(cleaned) > SUBPOOL_SIZE:
        steps += [PoolStep(f"subpool_{index + 1}", cleaned[start:start + SUBPOOL_SIZE])
                  for index, start in enumerate(range(0, len(cleaned), SUBPOOL_SIZE))]
    steps.append(PoolStep("individual_discriminatory_nat", cleaned))
    return tuple(steps)


@dataclass(frozen=True)
class PoolMember:
    donation_id: str
    disposition: Disposition
    next_step: str


@dataclass(frozen=True)
class PoolResolution:
    marker: Marker
    outcome: Outcome
    members: tuple[PoolMember, ...]

    def donations(self, disposition: Disposition) -> tuple[str, ...]:
        return tuple(m.donation_id for m in self.members
                     if m.disposition is disposition)

    @property
    def decision(self) -> ReleaseDecision:
        if self.donations(Disposition.DISCARD):
            return ReleaseDecision.DISCARD
        if self.donations(Disposition.HELD):
            return ReleaseDecision.HOLD
        return ReleaseDecision.RELEASE


def resolve_pool(marker: Marker, members: tuple[str, ...], outcome: Outcome,
                 individual: dict[str, Outcome] | None = None) -> PoolResolution:
    """Member dispositions from a pool outcome and individual retests.

    Non-reactive pool clears everyone; invalid pool holds everyone
    for a repeat pool; reactive pool holds each member until their
    individual discriminatory result lands -- reactive discards that
    donation, non-reactive clears it, invalid holds for a rerun.
    Individual results for a pool that never reacted are refused.
    """
    cleaned = _pool_members(marker, members)
    retests = individual or {}
    strangers = sorted(set(retests) - set(cleaned))
    if strangers:
        reject(f"{strangers[0]} is not in this pool", "unknown_pool_member")
    if retests and outcome is not Outcome.REACTIVE:
        reject("individual retests only follow a reactive pool",
               "pool_retest_without_reactive_pool")
    judged: list[PoolMember] = []
    for donation_id in cleaned:
        if outcome is Outcome.NONREACTIVE:
            judged.append(PoolMember(donation_id, Disposition.CLEAR, "none"))
        elif outcome is Outcome.INVALID:
            judged.append(PoolMember(donation_id, Disposition.HELD, "repeat_pool"))
        else:
            judged.append(_pool_member(donation_id, retests.get(donation_id)))
    return PoolResolution(marker, outcome, tuple(judged))


def _pool_member(donation_id: str, retest: Outcome | None) -> PoolMember:
    routes = {
        None: (Disposition.HELD, "individual_discriminatory_nat"),
        Outcome.NONREACTIVE: (Disposition.CLEAR, "none"),
        Outcome.REACTIVE: (Disposition.DISCARD, "donor_deferral"),
        Outcome.INVALID: (Disposition.HELD, "repeat_individual_nat"),
    }
    disposition, next_step = routes[retest]
    return PoolMember(donation_id, disposition, next_step)


@dataclass(frozen=True)
class YieldCounts:
    """Screening funnel counts for one marker or the whole panel."""

    tested: int
    initially_reactive: int
    repeat_reactive: int
    confirmed_positive: int
    confirmed_negative: int

    @property
    def confirmatory_resolved(self) -> int:
        return self.confirmed_positive + self.confirmed_negative


@dataclass(frozen=True)
class YieldAnalysis:
    counts: YieldCounts
    initial_rate: Fraction | None
    repeat_reactive_rate: Fraction | None
    confirmed_yield: Fraction | None
    positive_predictive_value: Fraction | None
    false_positive_share: Fraction | None


def _share(numerator: int, denominator: int) -> Fraction | None:
    return None if denominator == 0 else Fraction(numerator, denominator)


def analyse_yield(counts: YieldCounts) -> YieldAnalysis:
    """Exact yield fractions; empty denominators give ``None``.

    Confirmed yield is confirmed positives per donation tested -- the
    infections screening actually intercepted. Predictive value and
    false-positive share resolve over confirmatory outcomes only, so
    pending confirmations flatter neither figure.
    """
    funnel = (counts.tested, counts.initially_reactive, counts.repeat_reactive,
              counts.confirmatory_resolved)
    if min(funnel) < 0 or list(funnel) != sorted(funnel, reverse=True):
        reject(f"yield funnel {funnel} is not a narrowing sequence",
               "invalid_yield_counts")
    return YieldAnalysis(
        counts, _share(counts.initially_reactive, counts.tested),
        _share(counts.repeat_reactive, counts.tested),
        _share(counts.confirmed_positive, counts.tested),
        _share(counts.confirmed_positive, counts.confirmatory_resolved),
        _share(counts.confirmed_negative, counts.confirmatory_resolved))


def counts_from_results(results: tuple[MarkerResult, ...]) -> YieldCounts:
    """Funnel counts from recorded marker results."""
    states = [assess_marker(result).state for result in results]
    return YieldCounts(
        tested=len(results),
        initially_reactive=sum(r.initial is Outcome.REACTIVE for r in results),
        repeat_reactive=sum(r.repeat_reactive for r in results),
        confirmed_positive=states.count(MarkerState.CONFIRMED_POSITIVE),
        confirmed_negative=states.count(MarkerState.CONFIRMED_NEGATIVE))
