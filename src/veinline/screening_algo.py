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

from dataclasses import dataclass

from veinline.failures import reject
from veinline.validation import ParseableEnum

REPEAT_COUNT = 2  # duplicate repeats after an initially reactive result
SUBPOOL_SIZE = 6  # largest minipool split in one deconvolution stage
DAYS_PER_YEAR = 365  # donor-year the window-risk formula annualises over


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
