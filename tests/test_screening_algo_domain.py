"""Marker panel and the repeat-reactive state machine, exactly."""

from __future__ import annotations

from fractions import Fraction

from conftest import refused
from veinline import screening_algo as sa
from veinline.screening_algo import Marker, MarkerResult, Outcome

NR, R, INV = Outcome.NONREACTIVE, Outcome.REACTIVE, Outcome.INVALID


def test_panel_is_serology_then_nat_pools() -> None:
    assert [m.value for m in sa.PANEL] == [
        "hbsag", "anti_hbc", "anti_hcv", "hiv_ag_ab", "syphilis",
        "nat_hbv", "nat_hcv", "nat_hiv"]
    assert Marker.HBSAG.spec.label == "HBsAg"
    assert Marker.HIV_AG_AB.spec.confirmatory == "hiv_differentiation_immunoassay"
    assert all(m.spec.pool_size == 1 for m in sa.PANEL[:5])
    assert all(m.spec.assay is sa.AssayKind.NAT and m.spec.pool_size == 16
               for m in sa.PANEL[5:])
    assert Marker.parse("anti-hcv") is Marker.ANTI_HCV


def test_clear_held_and_resolved_states() -> None:
    clear = sa.assess_marker(MarkerResult(Marker.HBSAG, NR))
    assert (clear.state, clear.disposition, clear.next_step) == (
        sa.MarkerState.NONREACTIVE, sa.Disposition.CLEAR, "none")
    invalid = sa.assess_marker(MarkerResult(Marker.HBSAG, INV))
    assert (invalid.state, invalid.disposition) == (
        sa.MarkerState.INVALID_RETEST, sa.Disposition.HELD)
    awaiting = sa.assess_marker(MarkerResult(Marker.HBSAG, R, (NR,)))
    assert awaiting.next_step == "repeat_2_of_2"
    resolved = sa.assess_marker(MarkerResult(Marker.HBSAG, R, (NR, NR)))
    assert resolved.state is sa.MarkerState.INITIALLY_REACTIVE_RESOLVED
    assert resolved.disposition is sa.Disposition.CLEAR
    assert not resolved.repeat_reactive


def test_repeat_reactive_discards_even_when_confirmation_negative() -> None:
    judged = sa.assess_marker(MarkerResult(
        Marker.ANTI_HCV, R, (R, NR), sa.ConfirmatoryOutcome.NEGATIVE))
    assert judged.state is sa.MarkerState.CONFIRMED_NEGATIVE
    assert judged.disposition is sa.Disposition.DISCARD
    assert judged.repeat_reactive and not judged.confirmed_positive
    pending = sa.assess_marker(MarkerResult(Marker.SYPHILIS, R, (NR, R)))
    assert pending.next_step == "treponemal_particle_agglutination"


def test_impossible_sequence_refused() -> None:
    refused("invalid_screening_sequence",
            lambda: sa.assess_marker(MarkerResult(Marker.HBSAG, NR, (NR,))))


def _clear_panel() -> tuple[MarkerResult, ...]:
    return tuple(MarkerResult(marker, NR) for marker in sa.PANEL)


def test_panel_releases_only_when_every_marker_clear() -> None:
    panel = sa.evaluate_panel(_clear_panel())
    assert panel.decision is sa.ReleaseDecision.RELEASE
    assert panel.reasons == () and panel.next_steps == ()
    assert panel.markers(sa.Disposition.CLEAR) == sa.PANEL


def test_missing_and_pending_markers_hold() -> None:
    panel = sa.evaluate_panel(_clear_panel()[:-1])
    assert panel.decision is sa.ReleaseDecision.HOLD
    assert panel.missing == (Marker.NAT_HIV,)
    assert panel.reasons == ("nat_hiv:missing",)
    assert panel.next_steps == ("nat_hiv:test_marker",)
    pending = (MarkerResult(Marker.HBSAG, R), *_clear_panel()[1:])
    held = sa.evaluate_panel(pending)
    assert held.decision is sa.ReleaseDecision.HOLD
    assert held.reasons == ("hbsag:awaiting_repeat",)


def test_discard_outranks_hold_and_duplicate_refused() -> None:
    results = (MarkerResult(Marker.HBSAG, R, (R, NR)),
               MarkerResult(Marker.ANTI_HBC, INV), *_clear_panel()[2:-1])
    panel = sa.evaluate_panel(results)
    assert panel.decision is sa.ReleaseDecision.DISCARD
    assert panel.markers(sa.Disposition.DISCARD) == (Marker.HBSAG,)
    assert "hbsag:hbsag_neutralisation" in panel.next_steps
    refused("duplicate_screening_marker",
            lambda: sa.evaluate_panel((*_clear_panel(), _clear_panel()[0])))


def test_confirmatory_pathways_by_state() -> None:
    awaiting = sa.assess_marker(MarkerResult(Marker.NAT_HCV, R, (R, R)))
    assert sa.confirmatory_pathway(awaiting) == (
        "individual_discriminatory_nat", "donor_notification")
    positive = sa.assess_marker(MarkerResult(
        Marker.HIV_AG_AB, R, (R, NR), sa.ConfirmatoryOutcome.POSITIVE))
    assert positive.confirmed_positive
    assert sa.confirmatory_pathway(positive) == (
        "donor_deferral", "lookback_review", "partner_notification_review")
    indet = sa.assess_marker(MarkerResult(
        Marker.HBSAG, R, (NR, R), sa.ConfirmatoryOutcome.INDETERMINATE))
    assert sa.confirmatory_pathway(indet) == ("follow_up_sample", "hbsag_neutralisation")
    clear = sa.assess_marker(MarkerResult(Marker.HBSAG, NR))
    refused("no_confirmatory_pathway", lambda: sa.confirmatory_pathway(clear))


def test_window_period_risk_exact_fractions() -> None:
    assert sa.residual_risk(Marker.NAT_HCV, 10) == Fraction(7, 3_650_000)
    assert sa.residual_risk(Marker.ANTI_HCV, 10) == Fraction(66, 3_650_000)
    assert sa.agent_window("hbv") == 20 and sa.agent_window("hiv") == 9
    incidences = {"hbv": 5, "hcv": 10, "hiv": 2, "syphilis": 20}
    risks = sa.agent_residual_risks(incidences)
    assert risks["hbv"] == Fraction(1, 365_000)
    expected = (Fraction(5 * 20) + Fraction(10 * 7) + Fraction(2 * 9)
                + Fraction(20 * 30)) / (365 * 100_000)
    assert sa.panel_residual_risk(incidences) == expected
    refused("missing_incidence", lambda: sa.panel_residual_risk({"hbv": 1}))
    refused("unknown_agent", lambda: sa.agent_window("cmv"))
    refused("incidence_out_of_range", lambda: sa.residual_risk(Marker.HBSAG, -1))


MEMBERS = tuple(f"DON-{index}" for index in range(1, 17))


def test_deconvolution_plan_splits_sixteen_into_subpools() -> None:
    steps = sa.deconvolution_steps(Marker.NAT_HIV, MEMBERS)
    assert [(step.kind, len(step.members)) for step in steps] == [
        ("pool", 16), ("subpool_1", 6), ("subpool_2", 6), ("subpool_3", 4),
        ("individual_discriminatory_nat", 16)]
    small = sa.deconvolution_steps(Marker.NAT_HCV, MEMBERS[:4])
    assert [step.kind for step in small] == ["pool", "individual_discriminatory_nat"]
    refused("pool_marker_not_nat",
            lambda: sa.deconvolution_steps(Marker.HBSAG, MEMBERS[:4]))
    refused("pool_size_out_of_range",
            lambda: sa.deconvolution_steps(Marker.NAT_HIV, (*MEMBERS, "DON-17")))
    refused("duplicate_pool_member",
            lambda: sa.resolve_pool(Marker.NAT_HIV, ("DON-1", "DON-1"), NR))


def test_pool_resolution_dispositions() -> None:
    cleared = sa.resolve_pool(Marker.NAT_HBV, MEMBERS[:3], NR)
    assert cleared.decision is sa.ReleaseDecision.RELEASE
    assert cleared.donations(sa.Disposition.CLEAR) == MEMBERS[:3]
    invalid = sa.resolve_pool(Marker.NAT_HBV, MEMBERS[:3], INV)
    assert invalid.decision is sa.ReleaseDecision.HOLD
    assert {m.next_step for m in invalid.members} == {"repeat_pool"}
    reactive = sa.resolve_pool(Marker.NAT_HBV, MEMBERS[:4], R,
                               {"DON-1": NR, "DON-2": R, "DON-3": INV})
    assert reactive.decision is sa.ReleaseDecision.DISCARD
    assert reactive.donations(sa.Disposition.DISCARD) == ("DON-2",)
    assert reactive.donations(sa.Disposition.HELD) == ("DON-3", "DON-4")
    refused("unknown_pool_member", lambda: sa.resolve_pool(
        Marker.NAT_HBV, MEMBERS[:3], R, {"DON-9": NR}))
    refused("pool_retest_without_reactive_pool", lambda: sa.resolve_pool(
        Marker.NAT_HBV, MEMBERS[:3], NR, {"DON-1": NR}))


def test_yield_analysis_exact() -> None:
    counts = sa.YieldCounts(tested=1000, initially_reactive=40, repeat_reactive=25,
                            confirmed_positive=10, confirmed_negative=12)
    analysis = sa.analyse_yield(counts)
    assert analysis.initial_rate == Fraction(1, 25)
    assert analysis.repeat_reactive_rate == Fraction(1, 40)
    assert analysis.confirmed_yield == Fraction(1, 100)
    assert analysis.positive_predictive_value == Fraction(5, 11)
    assert analysis.false_positive_share == Fraction(6, 11)
    empty = sa.analyse_yield(sa.YieldCounts(0, 0, 0, 0, 0))
    assert empty.confirmed_yield is None
    assert empty.positive_predictive_value is None
    refused("invalid_yield_counts",
            lambda: sa.analyse_yield(sa.YieldCounts(10, 5, 6, 0, 0)))


def test_counts_from_results() -> None:
    results = (MarkerResult(Marker.HBSAG, NR), MarkerResult(Marker.HBSAG, R, (NR, NR)),
                MarkerResult(Marker.HBSAG, R, (R, NR), sa.ConfirmatoryOutcome.POSITIVE),
                MarkerResult(Marker.HBSAG, R, (R, R), sa.ConfirmatoryOutcome.NEGATIVE),
                MarkerResult(Marker.HBSAG, R, (R, NR)))
    assert sa.counts_from_results(results) == sa.YieldCounts(5, 4, 3, 1, 1)


def test_more_impossible_sequences_and_unknown_agent() -> None:
    for result in (MarkerResult(Marker.HBSAG, R, (NR, NR, NR)),
                   MarkerResult(Marker.HBSAG, R, (INV, NR)),
                   MarkerResult(Marker.HBSAG, R, (NR,),
                                sa.ConfirmatoryOutcome.POSITIVE),
                   MarkerResult(Marker.HBSAG, R, (NR, NR),
                                sa.ConfirmatoryOutcome.NEGATIVE)):
        refused("invalid_screening_sequence", lambda r=result: sa.assess_marker(r))
    refused("unknown_agent", lambda: sa.agent_residual_risks(
        {"hbv": 1, "hcv": 1, "hiv": 1, "syphilis": 1, "cmv": 1}))
