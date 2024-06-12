"""Temperature readings and excursion detection.

An excursion is a maximal run of consecutive out-of-band readings for
one location. A reading exactly on a band boundary is in band: the
band is the permitted range, inclusive at both ends, matching how the
component storage specs are written. Excursions are reported exactly
(start, end, count, worst deviation, direction) rather than collapsed
into a severity score, because the quality decision that follows —
hold, test, discard — needs the raw shape of the event.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from veinline.errors import ValidationError
from veinline.validation import require_float_range

# Plausibility window for a recorded reading: wider than any storage
# band so genuine excursions record fine, narrow enough that a slipped
# decimal point or a Fahrenheit value is refused instead of stored.
MIN_PLAUSIBLE_CELSIUS = -60.0
MAX_PLAUSIBLE_CELSIUS = 60.0


@dataclass(frozen=True)
class TemperatureReading:
    reading_id: str
    location_id: str
    recorded_at: datetime
    celsius: float
    actor: str
    notes: str = ""


def validate_celsius(celsius: float) -> float:
    return require_float_range(
        celsius,
        "celsius",
        minimum=MIN_PLAUSIBLE_CELSIUS,
        maximum=MAX_PLAUSIBLE_CELSIUS,
    )


def deviation(celsius: float, *, band: tuple[float, float]) -> float:
    """Distance outside the band; 0.0 when in band, boundaries included."""
    low, high = band
    if celsius < low:
        return low - celsius
    if celsius > high:
        return celsius - high
    return 0.0


@dataclass(frozen=True)
class Excursion:
    location_id: str
    started_at: datetime
    ended_at: datetime
    reading_count: int
    max_deviation_celsius: float
    direction: str  # "above", "below", or "mixed" within one run

    @property
    def duration_seconds(self) -> float:
        return (self.ended_at - self.started_at).total_seconds()

    def overlaps(self, start: datetime | None, end: datetime) -> bool:
        """True when the excursion intersects ``[start, end]``.

        A None start means "present since before records began", which
        overlaps any excursion that ended by ``end``.
        """
        if self.started_at > end:
            return False
        return start is None or self.ended_at >= start


def _close_run(
    run: list[TemperatureReading], *, band: tuple[float, float], location_id: str
) -> Excursion:
    low, high = band
    directions = {"above" if reading.celsius > high else "below" for reading in run}
    worst = max(deviation(r.celsius, band=(low, high)) for r in run)
    direction = directions.pop() if len(directions) == 1 else "mixed"
    return Excursion(
        location_id, run[0].recorded_at, run[-1].recorded_at, len(run), worst, direction
    )


def find_excursions(
    readings: tuple[TemperatureReading, ...], *, band: tuple[float, float]
) -> tuple[Excursion, ...]:
    """Group consecutive out-of-band readings into excursions.

    Readings are sorted by recorded time (then id, for same-instant
    readings) before grouping, so callers may pass query results in
    any order. All readings must belong to one location; mixing
    locations would fabricate runs across equipment.
    """
    if not readings:
        return ()
    location_ids = {reading.location_id for reading in readings}
    if len(location_ids) != 1:
        mixed_msg = f"readings span locations {sorted(location_ids)}"
        raise ValidationError(mixed_msg, code="mixed_location_readings")
    ordered = sorted(readings, key=lambda r: (r.recorded_at, r.reading_id))
    excursions: list[Excursion] = []
    run: list[TemperatureReading] = []
    for reading in ordered:
        if deviation(reading.celsius, band=band) > 0:
            run.append(reading)
        elif run:
            excursions.append(_close_run(run, band=band, location_id=ordered[0].location_id))
            run = []
    if run:
        excursions.append(_close_run(run, band=band, location_id=ordered[0].location_id))
    return tuple(excursions)
