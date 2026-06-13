"""Screening residual risk, NAT pooling, and yield analysis.

The marker panel algorithm lives in veinline.screening_panel and
is re-exported here."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from veinline.failures import reject
from veinline.screening_panel import (
    AGENTS,
    DAYS_PER_YEAR,
    INCIDENCE_BASE,
    MARKER_SPECS,
    MIN_POOL_SIZE,
    PANEL,
    REPEAT_COUNT,
    SUBPOOL_SIZE,
    AssayKind,
    ConfirmatoryOutcome,
    Disposition,
    Marker,
    MarkerAssessment,
    MarkerResult,
    MarkerSpec,
    MarkerState,
    Outcome,
    PanelAssessment,
    ReleaseDecision,
    assess_marker,
    confirmatory_pathway,
    evaluate_panel,
)
from veinline.validation import require_identifier

__all__ = [
    "AGENTS",
    "DAYS_PER_YEAR",
    "INCIDENCE_BASE",
    "MARKER_SPECS",
    "MIN_POOL_SIZE",
    "PANEL",
    "REPEAT_COUNT",
    "SUBPOOL_SIZE",
    "AssayKind",
    "ConfirmatoryOutcome",
    "Disposition",
    "Marker",
    "MarkerAssessment",
    "MarkerResult",
    "MarkerSpec",
    "MarkerState",
    "Outcome",
    "PanelAssessment",
    "PoolMember",
    "PoolResolution",
    "PoolStep",
    "ReleaseDecision",
    "YieldAnalysis",
    "YieldCounts",
    "agent_residual_risks",
    "agent_window",
    "analyse_yield",
    "assess_marker",
    "confirmatory_pathway",
    "counts_from_results",
    "deconvolution_steps",
    "evaluate_panel",
    "panel_residual_risk",
    "residual_risk",
    "resolve_pool",
]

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
