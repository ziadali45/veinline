"""Excursion detection: runs, boundaries, direction, overlap."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import NOW, raises_code
from veinline.temperature import (
    TemperatureReading,
    deviation,
    find_excursions,
    validate_celsius,
)

BAND = (2.0, 6.0)


def readings(*values: float, location_id: str = "FRIDGE-1") -> tuple[TemperatureReading, ...]:
    return tuple(
        TemperatureReading(
            reading_id=f"R-{index}",
            location_id=location_id,
            recorded_at=NOW + timedelta(minutes=30 * index),
            celsius=value,
            actor="nurse-1",
        )
        for index, value in enumerate(values)
    )


def test_deviation_boundaries_are_in_band() -> None:
    assert deviation(2.0, band=BAND) == 0.0
    assert deviation(6.0, band=BAND) == 0.0
    assert deviation(4.0, band=BAND) == 0.0
    assert deviation(6.5, band=BAND) == pytest.approx(0.5)
    assert deviation(1.25, band=BAND) == pytest.approx(0.75)


def test_no_readings_no_excursions() -> None:
    assert find_excursions((), band=BAND) == ()
    assert find_excursions(readings(2.0, 4.0, 6.0), band=BAND) == ()


def test_single_excursion_run_exact_shape() -> None:
    found = find_excursions(readings(4.0, 6.5, 8.0, 7.0, 5.0), band=BAND)
    assert len(found) == 1
    excursion = found[0]
    assert excursion.location_id == "FRIDGE-1"
    assert excursion.started_at == NOW + timedelta(minutes=30)
    assert excursion.ended_at == NOW + timedelta(minutes=90)
    assert excursion.reading_count == 3
    assert excursion.max_deviation_celsius == pytest.approx(2.0)
    assert excursion.direction == "above"
    assert excursion.duration_seconds == 3600.0


def test_two_runs_separated_by_boundary_reading() -> None:
    found = find_excursions(readings(7.0, 6.0, 1.0, 0.5, 4.0), band=BAND)
    assert len(found) == 2
    assert found[0].direction == "above"
    assert found[0].reading_count == 1
    assert found[0].duration_seconds == 0.0
    assert found[1].direction == "below"
    assert found[1].reading_count == 2
    assert found[1].max_deviation_celsius == pytest.approx(1.5)


def test_mixed_direction_run_without_in_band_reading() -> None:
    found = find_excursions(readings(4.0, 9.0, -3.0, 4.0), band=BAND)
    assert len(found) == 1
    assert found[0].direction == "mixed"
    assert found[0].max_deviation_celsius == pytest.approx(5.0)


def test_run_at_series_edges_and_unsorted_input() -> None:
    shuffled = tuple(reversed(readings(8.0, 8.5, 4.0, 1.0)))
    found = find_excursions(shuffled, band=BAND)
    assert [item.direction for item in found] == ["above", "below"]
    assert found[0].started_at == NOW
    assert found[1].ended_at == NOW + timedelta(minutes=90)


def test_mixed_locations_refused() -> None:
    mixed = readings(7.0) + readings(7.0, location_id="FRIDGE-2")
    with raises_code("mixed_location_readings"):
        find_excursions(mixed, band=BAND)


def test_excursion_overlap_with_presence_window() -> None:
    found = find_excursions(readings(4.0, 8.0, 8.0, 4.0), band=BAND)
    excursion = found[0]  # NOW+30m .. NOW+60m
    assert excursion.overlaps(NOW, NOW + timedelta(hours=2))
    assert excursion.overlaps(None, NOW + timedelta(hours=2))
    assert excursion.overlaps(NOW + timedelta(minutes=60), NOW + timedelta(hours=2))
    assert not excursion.overlaps(NOW + timedelta(minutes=61), NOW + timedelta(hours=2))
    assert not excursion.overlaps(NOW - timedelta(hours=2), NOW + timedelta(minutes=29))


@pytest.mark.parametrize("value", [-60.0, -40.0, 0.0, 24.0, 60.0])
def test_plausible_celsius_accepted(value: float) -> None:
    assert validate_celsius(value) == value


@pytest.mark.parametrize("value", [-60.1, 60.1, 98.6, float("nan")])
def test_implausible_celsius_refused(value: float) -> None:
    with raises_code("celsius_out_of_range"):
        validate_celsius(value)
