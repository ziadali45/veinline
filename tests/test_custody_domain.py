"""Sample registration and exact acceptance criteria."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from conftest import refused
from veinline.custody import (
    Container,
    LabSample,
    SampleCondition,
    SampleType,
    assess_acceptance,
    validate_sample,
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
