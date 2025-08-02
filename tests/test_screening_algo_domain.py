"""Marker panel and the repeat-reactive state machine, exactly."""

from __future__ import annotations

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
