"""Sample registration and exact acceptance criteria."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from conftest import refused
from veinline.custody import (
    Container,
    CustodyTransfer,
    LabSample,
    SampleCondition,
    SampleStatus,
    SampleType,
    assess_acceptance,
    current_holder,
    derive_aliquot,
    detect_gaps,
    disposal_due,
    retention_deadline,
    validate_disposal,
    validate_sample,
    validate_transfer,
)

COLLECTED = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)


def make_sample(**overrides: object) -> LabSample:
    values: dict[str, object] = {
        "sample_id": "SMP-1", "sample_type": SampleType.EDTA_WHOLE_BLOOD,
        "source_ref": "DON-1", "collected_at": COLLECTED, "collected_by": "ward-1",
        "container": Container.EDTA_TUBE, "volume_ml": Decimal("4.5")}
    values.update(overrides)
    return LabSample(**values)  # type: ignore[arg-type]


def decide(sample: LabSample, *, minutes: int = 60, condition: SampleCondition | None = None,
           temperature: str | None = "5"):
    return assess_acceptance(
        sample, condition or SampleCondition(),
        decided_at=COLLECTED + timedelta(minutes=minutes),
        temperature_celsius=Decimal(temperature) if temperature is not None else None)


def test_clean_sample_is_accepted_with_exact_transit() -> None:
    decision = decide(make_sample(), minutes=90)
    assert decision.accepted and decision.reason_codes == ()
    assert decision.transit_minutes == Fraction(90)
    assert decision.transit_deadline == COLLECTED + timedelta(hours=72)
    assert decision.volume_shortfall_ml is None
    assert decision.temperature_deviation_celsius == 0


@pytest.mark.parametrize(("overrides", "condition", "minutes", "temperature", "reasons"), [
    ({}, SampleCondition(mislabelled=True), 60, "5", ("mislabelled",)),
    ({"container": Container.PLAIN_BOTTLE}, SampleCondition(), 60, "5",
     ("wrong_container",)),
    ({}, SampleCondition(haemolysed=True), 60, "5", ("haemolysed",)),
    ({}, SampleCondition(clotted=True), 60, "5", ("clotted",)),
    ({"volume_ml": Decimal("2.5")}, SampleCondition(), 60, "5",
     ("insufficient_volume",)),
    ({}, SampleCondition(), 4321, "5", ("expired_transit_time",)),
    ({}, SampleCondition(), 60, "8.5", ("temperature_out_of_range",)),
])
def test_each_criterion_rejects_by_name(overrides: dict[str, object],
                                        condition: SampleCondition, minutes: int,
                                        temperature: str, reasons: tuple[str, ...]) -> None:
    decision = decide(make_sample(**overrides), minutes=minutes, condition=condition,
                      temperature=temperature)
    assert not decision.accepted and decision.reason_codes == reasons


def test_bounds_are_inclusive_and_shortfall_is_exact() -> None:
    at_bounds = make_sample(volume_ml=Decimal("3"))
    assert decide(at_bounds, minutes=4320, temperature="8").accepted
    assert decide(at_bounds, minutes=4320, temperature="2").accepted
    short = decide(make_sample(volume_ml=Decimal("2.75")))
    assert short.volume_shortfall_ml == Fraction(1, 4)
    warm = decide(make_sample(), temperature="9.25")
    assert warm.temperature_deviation_celsius == Fraction(5, 4)


def test_criteria_follow_the_sample_type() -> None:
    serum = make_sample(sample_type=SampleType.SERUM, container=Container.SERUM_TUBE)
    assert decide(serum, condition=SampleCondition(clotted=True)).accepted
    cord = make_sample(sample_type=SampleType.CORD_BLOOD, volume_ml=Decimal("1"))
    assert decide(cord, condition=SampleCondition(haemolysed=True)).accepted
    citrate = make_sample(sample_type=SampleType.CITRATE_PLASMA,
                          container=Container.CITRATE_TUBE, volume_ml=Decimal("1.8"))
    assert decide(citrate, minutes=240, temperature="25").accepted
    late = decide(citrate, minutes=241, temperature="25")
    assert late.reason_codes == ("expired_transit_time",)


def test_all_failures_are_named_in_order() -> None:
    sample = make_sample(container=Container.SERUM_TUBE, volume_ml=Decimal("1"))
    decision = decide(sample, minutes=5000,
                      condition=SampleCondition(haemolysed=True, clotted=True,
                                                mislabelled=True),
                      temperature="30")
    assert decision.reason_codes == (
        "mislabelled", "wrong_container", "haemolysed", "clotted",
        "insufficient_volume", "expired_transit_time", "temperature_out_of_range")


def test_registration_refuses_unusable_input() -> None:
    refused("volume_ml_out_of_range",
            lambda: validate_sample(make_sample(volume_ml=Decimal("0"))))
    refused("invalid_source_ref",
            lambda: validate_sample(make_sample(source_ref="not a ref!")))
    refused("sample_parent_is_self",
            lambda: validate_sample(make_sample(parent_sample_id="SMP-1")))
    refused("decided_before_collected", lambda: decide(make_sample(), minutes=-1))
    refused("temperature_celsius_out_of_range",
            lambda: decide(make_sample(), temperature="99"))
    assert decide(make_sample(), temperature=None).temperature_deviation_celsius is None


def make_transfer(**overrides: object):

    values: dict[str, object] = {
        "transfer_id": "TR-1", "sample_id": "SMP-1", "from_holder": "ward-1",
        "to_holder": "courier-1", "dispatched_at": COLLECTED + timedelta(hours=1),
        "received_at": COLLECTED + timedelta(hours=2)}
    values.update(overrides)
    return CustodyTransfer(**values)  # type: ignore[arg-type]


def test_clean_chain_has_no_gaps_and_tracks_holder() -> None:

    first = make_transfer()
    second = make_transfer(transfer_id="TR-2", from_holder="courier-1",
                           to_holder="lab-1", dispatched_at=COLLECTED + timedelta(hours=3),
                           received_at=COLLECTED + timedelta(hours=3, minutes=30))
    assert detect_gaps(make_sample(), (second, first)) == ()
    assert current_holder(make_sample(), (first, second)) == "lab-1"
    assert current_holder(make_sample(), ()) == "ward-1"


def test_missing_handover_gap_is_exact() -> None:

    stranger = make_transfer(from_holder="porter-9",
                             dispatched_at=COLLECTED + timedelta(hours=2, minutes=15),
                             received_at=COLLECTED + timedelta(hours=3))
    (gap,) = detect_gaps(make_sample(), (stranger,))
    assert gap.reason == "unaccounted_holder"
    assert gap.expected_holder == "ward-1" and gap.recorded_holder == "porter-9"
    assert gap.start_at == COLLECTED and gap.minutes == Fraction(135)


def test_overlap_and_overdue_receipt_gaps() -> None:

    first = make_transfer(received_at=COLLECTED + timedelta(hours=4))
    early = make_transfer(transfer_id="TR-2", from_holder="courier-1", to_holder="lab-1",
                          dispatched_at=COLLECTED + timedelta(hours=3),
                          received_at=COLLECTED + timedelta(hours=5))
    (overlap,) = detect_gaps(make_sample(), (first, early))
    assert overlap.reason == "overlapping_custody" and overlap.minutes == Fraction(60)
    open_transfer = make_transfer(received_at=None)
    as_of = COLLECTED + timedelta(hours=1) + timedelta(minutes=4320 + 45)
    (overdue,) = detect_gaps(make_sample(), (open_transfer,), as_of=as_of)
    assert overdue.reason == "receipt_overdue" and overdue.minutes == Fraction(45)
    assert detect_gaps(make_sample(), (open_transfer,),
                       as_of=COLLECTED + timedelta(hours=2)) == ()


def test_transfer_validation() -> None:

    refused("transfer_same_holder",
            lambda: validate_transfer(make_transfer(to_holder="ward-1")))
    refused("received_before_dispatched",
            lambda: validate_transfer(make_transfer(received_at=COLLECTED)))
    refused("receipt_facts_without_receipt",
            lambda: validate_transfer(make_transfer(received_at=None, clotted=True)))
    received = validate_transfer(make_transfer(temperature_celsius=Decimal("4.5")))
    assert received.temperature_celsius == Decimal("4.5") and not received.is_open


def test_aliquot_derivation_and_retention() -> None:
    retain_until = COLLECTED + timedelta(days=7)
    parent = replace(make_sample(), status=SampleStatus.ACCEPTED,
                     retain_until=retain_until)
    child = derive_aliquot(parent, "SMP-1A", Decimal("1.5"), Container.PLAIN_BOTTLE,
                           derived_at=COLLECTED + timedelta(hours=5), derived_by="tech-1")
    assert child.is_aliquot and child.parent_sample_id == "SMP-1"
    assert child.status is SampleStatus.ACCEPTED and child.retain_until == retain_until
    assert child.source_ref == parent.source_ref
    refused("aliquot_exceeds_parent", lambda: derive_aliquot(
        parent, "SMP-1B", Decimal("5"), Container.PLAIN_BOTTLE,
        derived_at=COLLECTED, derived_by="tech-1"))
    refused("aliquot_parent_not_accepted", lambda: derive_aliquot(
        make_sample(), "SMP-1B", Decimal("1"), Container.PLAIN_BOTTLE,
        derived_at=COLLECTED, derived_by="tech-1"))
    assert retention_deadline(parent, decided_at=COLLECTED, accepted=True) == retain_until
    rejected_until = retention_deadline(parent, decided_at=COLLECTED, accepted=False)
    assert rejected_until == COLLECTED + timedelta(hours=24)
    assert not disposal_due(parent, retain_until - timedelta(seconds=1))
    assert disposal_due(parent, retain_until)
    refused("retention_not_expired", lambda: validate_disposal(
        parent, disposed_at=COLLECTED, method="incineration"))
    assert validate_disposal(parent, disposed_at=retain_until,
                             method=" incineration ") == "incineration"
    refused("sample_not_disposable", lambda: validate_disposal(
        make_sample(), disposed_at=retain_until, method="incineration"))
