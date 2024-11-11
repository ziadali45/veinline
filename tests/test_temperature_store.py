"""Repository: temperature readings and excursion detection."""

from __future__ import annotations

from datetime import timedelta

from conftest import ACTOR, NOW, refused
from inventory_helpers import fridge
from veinline.location_store import LocationStore
from veinline.locations import LocationStatus
from veinline.store import Store
from veinline.temperature_store import TemperatureStore


def record(store: Store, location_id: str, celsius: float) -> None:
    TemperatureStore(store).record_reading(location_id, celsius, actor=ACTOR, at=NOW)


def record_series(store: Store, location_id: str, values: list[float], *,
                  start_offset_min: int = 0) -> None:
    recorder = TemperatureStore(store)
    for index, value in enumerate(values):
        at = NOW + timedelta(minutes=start_offset_min + 30 * index)
        recorder.record_reading(location_id, value, actor=ACTOR, at=at)


def test_record_and_list_readings_with_range_filter(store: Store) -> None:
    fridge(store, "FRIDGE-TL")
    record_series(store, "FRIDGE-TL", [4.0, 5.0, 4.5])
    readings = TemperatureStore(store).list_readings("FRIDGE-TL")
    assert [reading.celsius for reading in readings] == [4.0, 5.0, 4.5]
    assert readings[0].actor == ACTOR
    window = TemperatureStore(store).list_readings("FRIDGE-TL", since=NOW + timedelta(minutes=30),
                                                   until=NOW + timedelta(minutes=30))
    assert [reading.celsius for reading in window] == [5.0]
    audit = store.audit_trail("storage_location", "FRIDGE-TL")
    assert [row["action"] for row in audit].count("inventory.temperature_record") == 3


def test_record_reading_refusals(store: Store) -> None:
    fridge(store, "FRIDGE-TR")
    refused("celsius_out_of_range", lambda: record(store, "FRIDGE-TR", 98.6))
    refused("location_not_found", lambda: record(store, "NOPE-TR", 4.0))
    LocationStore(store).transition_location("FRIDGE-TR", LocationStatus.DECOMMISSIONED,
                                             actor=ACTOR)
    refused("location_decommissioned", lambda: record(store, "FRIDGE-TR", 4.0))


def test_excursions_against_location_band(store: Store) -> None:
    fridge(store, "FRIDGE-EX")
    record_series(store, "FRIDGE-EX", [4.0, 7.5, 9.0, 6.0, 1.0, 4.0])
    found = TemperatureStore(store).excursions("FRIDGE-EX")
    assert len(found) == 2
    assert (found[0].direction, found[0].reading_count) == ("above", 2)
    assert found[0].max_deviation_celsius == 3.0
    assert (found[1].direction, found[1].max_deviation_celsius) == ("below", 1.0)
    since = TemperatureStore(store).excursions("FRIDGE-EX", since=NOW + timedelta(hours=2))
    assert [item.direction for item in since] == ["below"]
