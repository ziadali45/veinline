"""Domain tests: shipment lifecycle, transport temperatures, unit returns."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from conftest import refused
from veinline.blood import ComponentType
from veinline.transport import (
    MAX_PLAUSIBLE_CELSIUS,
    MIN_PLAUSIBLE_CELSIUS,
    MIN_REMAINING_SHELF_HOURS,
    RETURN_WINDOW_HOURS,
    CustodyEventKind,
    ReturnFacts,
    ShipmentStatus,
    TemperatureObservation,
    TransportAssessment,
    assess_return,
    assess_transport,
    shipment_transition_refusal,
)

BASE = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)


def reading(minutes: int, celsius: float) -> TemperatureObservation:
    return TemperatureObservation(BASE + timedelta(minutes=minutes), celsius)


def facts(**overrides: object) -> ReturnFacts:
    defaults: dict[str, object] = {
        "component_type": ComponentType.RED_CELLS,
        "issued_at": BASE,
        "returned_at": BASE + 10 * HOUR,
        "unit_expires_at": BASE + timedelta(days=10),
        "seal_intact": True,
        "minimum_celsius": 3.0,
        "maximum_celsius": 5.0,
    }
    return ReturnFacts(**{**defaults, **overrides})  # type: ignore[arg-type]


def test_shipment_transition_matrix() -> None:
    allowed = {
        (ShipmentStatus.PACKED, ShipmentStatus.IN_TRANSIT),
        (ShipmentStatus.PACKED, ShipmentStatus.CANCELLED),
        (ShipmentStatus.IN_TRANSIT, ShipmentStatus.DELIVERED),
    }
    for current in ShipmentStatus:
        for target in ShipmentStatus:
            if target is current:
                expected: str | None = "shipment_status_unchanged"
            elif (current, target) in allowed:
                expected = None
            else:
                expected = "shipment_transition_forbidden"
            assert shipment_transition_refusal(current, target) == expected, (current, target)


def test_enum_parsing() -> None:
    assert ShipmentStatus.parse("in-transit") is ShipmentStatus.IN_TRANSIT
    assert CustodyEventKind.parse("handed over") is CustodyEventKind.HANDED_OVER
    assert CustodyEventKind.parse("returned") is CustodyEventKind.RETURNED
    refused("unknown_shipment_status", lambda: ShipmentStatus.parse("lost"))
    refused("unknown_custody_event_kind", lambda: CustodyEventKind.parse("dropped"))


@pytest.mark.parametrize(
    ("observed_at", "celsius", "code"),
    [
        (datetime(2026, 12, 24, 8, 0), 4.0, "naive_datetime"),
        (BASE, math.nan, "temperature_not_numeric"),
        (BASE, -60.1, "temperature_out_of_range"),
        (BASE, 60.1, "temperature_out_of_range"),
        (BASE, math.inf, "temperature_out_of_range"),
    ],
)
def test_observation_validation(observed_at: datetime, celsius: float, code: str) -> None:
    refused(code, lambda: TemperatureObservation(observed_at, celsius))


def test_observation_plausible_bounds_accepted() -> None:
    bounds = (MIN_PLAUSIBLE_CELSIUS, MAX_PLAUSIBLE_CELSIUS)
    assert bounds == (-60.0, 60.0)
    assert tuple(reading(0, bound).celsius for bound in bounds) == bounds


def test_assessment_in_band_bounds_inclusive_and_unsorted() -> None:
    # Red-cell band is 2..6 C; both bounds themselves are in band.
    assessment = assess_transport(
        ComponentType.RED_CELLS, (reading(60, 4.5), reading(0, 2.0), reading(30, 6.0))
    )
    assert assessment == TransportAssessment(
        component_type=ComponentType.RED_CELLS,
        readings=3,
        minimum_celsius=2.0,
        maximum_celsius=6.0,
        excursion=False,
        worst_deviation_celsius=0.0,
        minutes_outside_band=0.0,
    )


def test_assessment_excursion_step_hold_minutes() -> None:
    # Step-hold: 8.0 C holds for the 30 minutes until the next sample
    # and 1.0 C for 15 minutes; the in-band samples and the final
    # out-of-band sample contribute no duration.
    assessment = assess_transport(
        ComponentType.RED_CELLS,
        (
            reading(0, 4.0),
            reading(10, 8.0),
            reading(40, 1.0),
            reading(55, 4.0),
            reading(70, 9.5),
        ),
    )
    assert assessment == TransportAssessment(
        component_type=ComponentType.RED_CELLS,
        readings=5,
        minimum_celsius=1.0,
        maximum_celsius=9.5,
        excursion=True,
        worst_deviation_celsius=3.5,
        minutes_outside_band=45.0,
    )


def test_assessment_single_frozen_reading_has_no_duration() -> None:
    # Plasma band is -40..-25 C, so -20 C deviates by exactly 5 C.
    assessment = assess_transport(ComponentType.PLASMA, (reading(0, -20.0),))
    assert assessment == TransportAssessment(
        component_type=ComponentType.PLASMA,
        readings=1,
        minimum_celsius=-20.0,
        maximum_celsius=-20.0,
        excursion=True,
        worst_deviation_celsius=5.0,
        minutes_outside_band=0.0,
    )


def test_assessment_empty_readings() -> None:
    assessment = assess_transport(ComponentType.PLATELETS, ())
    assert assessment == TransportAssessment(
        component_type=ComponentType.PLATELETS,
        readings=0,
        minimum_celsius=None,
        maximum_celsius=None,
        excursion=False,
        worst_deviation_celsius=0.0,
        minutes_outside_band=0.0,
    )


def test_assessment_duplicate_instant_refused() -> None:
    same_instant = BASE.astimezone(timezone(timedelta(hours=2)))
    refused(
        "duplicate_temperature_observation",
        lambda: assess_transport(
            ComponentType.RED_CELLS,
            (TemperatureObservation(BASE, 4.0), TemperatureObservation(same_instant, 5.0)),
        ),
    )


def test_return_policy_constants() -> None:
    assert RETURN_WINDOW_HOURS == {
        ComponentType.WHOLE_BLOOD: 72,
        ComponentType.RED_CELLS: 72,
        ComponentType.PLASMA: 24,
        ComponentType.PLATELETS: 24,
        ComponentType.CRYOPRECIPITATE: 24,
    }
    assert (MIN_REMAINING_SHELF_HOURS,) == (24,)


def test_return_accepted_detail_mentions_numbers() -> None:
    decision = assess_return(facts())
    assert decision.reenter_stock is True
    assert decision.reason_code == "return_accepted"
    for fragment in ("10.0h", "72h window", "3.0..5.0 C", "2.0..6.0 C", "230.0h"):
        assert fragment in decision.detail


@pytest.mark.parametrize(
    ("overrides", "code", "fragment"),
    [
        ({"returned_at": BASE - HOUR}, "return_before_issue", "1.0h before"),
        ({"seal_intact": False}, "seal_broken", "seal not intact"),
        ({"minimum_celsius": None}, "temperature_not_recorded", "2.0..6.0 C"),
        ({"maximum_celsius": None}, "temperature_not_recorded", "10.0h away"),
        ({"maximum_celsius": 6.1}, "temperature_excursion", "3.0..6.1 C"),
        ({"minimum_celsius": 1.9}, "temperature_excursion", "1.9..5.0 C"),
        (
            {
                "component_type": ComponentType.PLASMA,
                "minimum_celsius": -30.0,
                "maximum_celsius": -20.0,
            },
            "temperature_excursion",
            "-40.0..-25.0 C",
        ),
        (
            {"returned_at": BASE + 72 * HOUR + SECOND},
            "return_window_exceeded",
            "beyond the 72h window",
        ),
        (
            {
                "component_type": ComponentType.PLATELETS,
                "returned_at": BASE + 24 * HOUR + SECOND,
                "minimum_celsius": 21.0,
                "maximum_celsius": 23.0,
            },
            "return_window_exceeded",
            "beyond the 24h window",
        ),
        (
            {"unit_expires_at": BASE + 34 * HOUR},
            "insufficient_shelf_life",
            "only 24.0h of shelf life",
        ),
        (
            {"unit_expires_at": BASE + 9 * HOUR},
            "insufficient_shelf_life",
            "more than 24h is required",
        ),
    ],
)
def test_return_refusals(overrides: dict[str, object], code: str, fragment: str) -> None:
    decision = assess_return(facts(**overrides))
    assert decision.reenter_stock is False
    assert decision.reason_code == code
    assert fragment in decision.detail


def test_return_boundary_instants_accepted() -> None:
    # Exactly at the 72h window deadline, band edges inclusive.
    at_deadline = assess_return(
        facts(returned_at=BASE + 72 * HOUR, minimum_celsius=2.0, maximum_celsius=6.0)
    )
    assert (at_deadline.reenter_stock, at_deadline.reason_code) == (True, "return_accepted")
    # Strictly more than 24h of shelf life, by one second.
    shelf_edge = assess_return(facts(unit_expires_at=BASE + 34 * HOUR + SECOND))
    assert (shelf_edge.reenter_stock, shelf_edge.reason_code) == (True, "return_accepted")
    # Frozen component at its 24h deadline with band edges inclusive.
    plasma = assess_return(
        facts(
            component_type=ComponentType.PLASMA,
            returned_at=BASE + 24 * HOUR,
            minimum_celsius=-40.0,
            maximum_celsius=-25.0,
        )
    )
    assert (plasma.reenter_stock, plasma.reason_code) == (True, "return_accepted")


def test_return_check_order_is_stable() -> None:
    before_issue = assess_return(facts(returned_at=BASE - HOUR, seal_intact=False))
    assert before_issue.reason_code == "return_before_issue"
    broken_seal = assess_return(facts(seal_intact=False, maximum_celsius=9.0))
    assert broken_seal.reason_code == "seal_broken"
    unrecorded = assess_return(facts(minimum_celsius=None, returned_at=BASE + 100 * HOUR))
    assert unrecorded.reason_code == "temperature_not_recorded"
    excursion = assess_return(facts(maximum_celsius=9.0, returned_at=BASE + 100 * HOUR))
    assert excursion.reason_code == "temperature_excursion"


def test_return_malformed_input_raises() -> None:
    refused("temperature_not_numeric", lambda: assess_return(facts(minimum_celsius=math.nan)))
    refused("temperature_not_numeric", lambda: assess_return(facts(maximum_celsius=math.nan)))
    refused(
        "naive_datetime",
        lambda: assess_return(facts(returned_at=datetime(2026, 12, 24, 18, 0))),
    )
