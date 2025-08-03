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
