"""Custody persistence: chain, decisions, aliquots, disposal."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

from conftest import ACTOR, refused
from custody_helpers import COLLECTED, at, make_sample, make_transfer
from veinline.custody import Container, SampleCondition, SampleStatus
from veinline.custody_store import CustodyStore
from veinline.store import Store


def test_register_dispatch_receive_accept_timeline(store: Store) -> None:
    custody = CustodyStore(store)
    sample = custody.register_sample(make_sample(), actor=ACTOR)
    assert sample.status is SampleStatus.REGISTERED
    refused("duplicate_sample", lambda: custody.register_sample(make_sample(), actor=ACTOR))
    custody.dispatch(make_transfer(), actor=ACTOR)
    refused("open_transfer_exists",
            lambda: custody.dispatch(make_transfer("TR-2"), actor=ACTOR))
    received = custody.receive("TR-1", received_at=at(2),
                               temperature_celsius=Decimal("5.5"), actor=ACTOR)
    assert not received.is_open and received.temperature_celsius == Decimal("5.5")
    refused("transfer_already_received",
            lambda: custody.receive("TR-1", received_at=at(3), actor=ACTOR))
    outcome = custody.decide("SMP-1", actor=ACTOR, at=at(3))
    assert outcome.decision.accepted
    assert outcome.sample.status is SampleStatus.ACCEPTED
    assert outcome.sample.retain_until == COLLECTED + timedelta(days=7)
    refused("sample_already_decided", lambda: custody.decide("SMP-1", actor=ACTOR, at=at(4)))
    timeline = custody.timeline("SMP-1", as_of=at(4))
    assert timeline.gaps == () and timeline.holder == "courier-1"
    assert [entry.transfer_id for entry in timeline.transfers] == ["TR-1"]


def test_receipt_condition_rejects_and_lists(store: Store) -> None:
    custody = CustodyStore(store)
    custody.register_sample(make_sample(volume_ml=Decimal("2")), actor=ACTOR)
    custody.dispatch(make_transfer(), actor=ACTOR)
    custody.receive("TR-1", received_at=at(2),
                    condition=SampleCondition(clotted=True),
                    temperature_celsius=Decimal("12"), actor=ACTOR)
    outcome = custody.decide("SMP-1", actor=ACTOR, at=at(3))
    assert outcome.decision.reason_codes == (
        "clotted", "insufficient_volume", "temperature_out_of_range")
    assert outcome.sample.rejection_reasons == outcome.decision.reason_codes
    assert outcome.sample.retain_until == at(3) + timedelta(hours=24)
    assert [entry.sample_id for entry in custody.list_rejected()] == ["SMP-1"]
    assert custody.retention_due(at(3) + timedelta(hours=23)) == ()
    due = custody.retention_due(at(3) + timedelta(hours=24))
    assert [entry.sample_id for entry in due] == ["SMP-1"]
    disposed = custody.dispose("SMP-1", method="incineration", actor=ACTOR,
                               at=at(3) + timedelta(hours=24))
    assert disposed.status is SampleStatus.DISPOSED
    assert disposed.disposal_method == "incineration"
    refused("sample_disposed", lambda: custody.dispatch(make_transfer("TR-9"), actor=ACTOR))


def test_gap_is_recorded_not_refused(store: Store) -> None:
    custody = CustodyStore(store)
    custody.register_sample(make_sample(), actor=ACTOR)
    custody.dispatch(make_transfer(from_holder="porter-9", dispatched_at=at(2, 15)),
                     actor=ACTOR)
    custody.receive("TR-1", received_at=at(3), actor=ACTOR)
    (gap,) = custody.timeline("SMP-1").gaps
    assert gap.reason == "unaccounted_holder" and gap.minutes == Fraction(135)


def test_aliquots_share_parent_volume(store: Store) -> None:
    custody = CustodyStore(store)
    custody.register_sample(make_sample(), actor=ACTOR)
    refused("aliquot_parent_not_accepted", lambda: custody.derive_aliquot(
        "SMP-1", "SMP-1A", Decimal("1"), Container.PLAIN_BOTTLE, actor=ACTOR, at=at(1)))
    custody.decide("SMP-1", actor=ACTOR, at=at(1))
    child = custody.derive_aliquot("SMP-1", "SMP-1A", Decimal("3"),
                                   Container.PLAIN_BOTTLE, actor=ACTOR, at=at(2))
    assert child.parent_sample_id == "SMP-1" and child.status is SampleStatus.ACCEPTED
    refused("aliquot_exceeds_parent_remaining", lambda: custody.derive_aliquot(
        "SMP-1", "SMP-1B", Decimal("2"), Container.PLAIN_BOTTLE, actor=ACTOR, at=at(2)))
    custody.derive_aliquot("SMP-1", "SMP-1B", Decimal("1.5"),
                           Container.PLAIN_BOTTLE, actor=ACTOR, at=at(2))
    timeline = custody.timeline("SMP-1")
    assert [entry.sample_id for entry in timeline.aliquots] == ["SMP-1A", "SMP-1B"]
    refused("retention_not_expired", lambda: custody.dispose(
        "SMP-1", method="incineration", actor=ACTOR, at=at(3)))


def test_unknown_sample_and_blank_actor(store: Store) -> None:
    custody = CustodyStore(store)
    refused("sample_not_found", lambda: custody.get_sample("SMP-404"))
    refused("blank_actor", lambda: custody.register_sample(make_sample(), actor=" "))
    refused("sample_must_start_registered", lambda: custody.register_sample(
        make_sample(status=SampleStatus.ACCEPTED), actor=ACTOR))
    assert custody.list_samples() == ()


def test_dispatch_refuses_closed_or_early_transfers(store: Store) -> None:
    custody = CustodyStore(store)
    custody.register_sample(make_sample(), actor=ACTOR)
    refused("transfer_must_start_open", lambda: custody.dispatch(
        make_transfer(received_at=at(2)), actor=ACTOR))
    refused("dispatched_before_collected", lambda: custody.dispatch(
        make_transfer(dispatched_at=at(-1)), actor=ACTOR))
