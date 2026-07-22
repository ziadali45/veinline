"""Days of cover and alert levels for one stock cell.

The leaf half of the shortage playbook: exact cover arithmetic (a
``Fraction``, never rounded to a float), per-component alert bands,
and hysteresis so a level does not flap on a single delivery --
escalation is immediate, de-escalation must clear the exit threshold
and steps down one level per assessment. Assessments, standing, and
transfers live in ``veinline.shortage``, which re-exports the public
names here so existing callers keep working.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import ceil

from veinline import blood, validation

MAX_AVAILABLE_UNITS = 1_000_000
# Daily use is exact: a cell issuing one unit a week is 1/7, and the
# ceiling keeps a mistyped denominator from inventing a shortage.
MAX_DAILY_USE = Fraction(100_000)


class AlertLevel(validation.ParseableEnum):
    GREEN = "green"
    AMBER = "amber"
    RED = "red"

    @property
    def severity(self) -> int:
        return _SEVERITY[self]

    @property
    def alerting(self) -> bool:
        """Amber and red both demand playbook action; green does not."""
        return self is not AlertLevel.GREEN


_SEVERITY = {AlertLevel.GREEN: 0, AlertLevel.AMBER: 1, AlertLevel.RED: 2}
_STEP_DOWN = {AlertLevel.RED: AlertLevel.AMBER, AlertLevel.AMBER: AlertLevel.GREEN,
              AlertLevel.GREEN: AlertLevel.GREEN}


@dataclass(frozen=True)
class CoverThresholds:
    """Exact day floors for one component and its hysteresis margin.

    ``red_below``/``amber_below`` are exclusive floors: cover equal
    to a floor is the better level. ``exit_margin`` is added to a
    floor to leave the worse level, so entering amber at 4.9 days
    (red cells) and leaving it again needs 6.0, not 5.0.
    """

    red_below: Fraction
    amber_below: Fraction
    exit_margin: Fraction


# Red cells and whole blood share bands (under 3 days red, under 5
# amber), as do the frozen components (under a week red, under a
# fortnight amber, two days to stand down); one frozen instance each.
_RED_CELL_BANDS = CoverThresholds(Fraction(3), Fraction(5), Fraction(1))
_FROZEN_BANDS = CoverThresholds(Fraction(7), Fraction(14), Fraction(2))
THRESHOLDS: dict[blood.ComponentType, CoverThresholds] = {
    blood.ComponentType.WHOLE_BLOOD: _RED_CELL_BANDS,
    blood.ComponentType.RED_CELLS: _RED_CELL_BANDS,
    # Platelets turn over in days: under 2 red, under 3 amber, and
    # only half a day of margin or the shelf expires inside it.
    blood.ComponentType.PLATELETS: CoverThresholds(Fraction(2), Fraction(3), Fraction(1, 2)),
    blood.ComponentType.PLASMA: _FROZEN_BANDS,
    blood.ComponentType.CRYOPRECIPITATE: _FROZEN_BANDS,
}


def thresholds_for(component_type: blood.ComponentType) -> CoverThresholds:
    return THRESHOLDS[component_type]


def raw_level(component_type: blood.ComponentType, cover: Fraction | None) -> AlertLevel:
    """Band for ``cover`` alone, before hysteresis; None is unbounded."""
    if cover is None:
        return AlertLevel.GREEN
    cover_bands = thresholds_for(component_type)
    if cover < cover_bands.red_below:
        return AlertLevel.RED
    return AlertLevel.AMBER if cover < cover_bands.amber_below else AlertLevel.GREEN


def exit_threshold(component_type: blood.ComponentType, level: AlertLevel) -> Fraction | None:
    """Cover needed to step down out of ``level``; green has no exit."""
    bands = thresholds_for(component_type)
    floors = {AlertLevel.RED: bands.red_below, AlertLevel.AMBER: bands.amber_below}
    floor = floors.get(level)
    return None if floor is None else floor + bands.exit_margin


def effective_level(component_type: blood.ComponentType, cover: Fraction | None,
                    previous: AlertLevel | None) -> AlertLevel:
    """Level after hysteresis against the cell's previous level.

    Worsening (or no previous assessment) takes the raw band at
    once. Improving steps down one level only when cover clears
    that level's exit threshold; unbounded cover clears every exit
    but still steps down one level per assessment.
    """
    raw = raw_level(component_type, cover)
    if previous is None or raw.severity >= previous.severity:
        return raw
    needed = exit_threshold(component_type, previous)
    if cover is None or (needed is not None and cover >= needed):
        return _STEP_DOWN[previous]
    return previous


def cover_days(available_units: int, daily_use: Fraction) -> Fraction | None:
    """Exact days the cell lasts; None when daily use is zero."""
    _checked_inputs(available_units, daily_use)
    return None if daily_use == 0 else Fraction(available_units) / daily_use


def _checked_inputs(available_units: int, daily_use: Fraction) -> None:
    validation.require_int_range(available_units, "available_units",
                      minimum=0, maximum=MAX_AVAILABLE_UNITS)
    validation.require_exact_in_band(daily_use, "daily_use", (Fraction(0), MAX_DAILY_USE))



def units_to_reach(available_units: int, daily_use: Fraction,
                   cover_floor: Fraction) -> int:
    """Whole units to add so cover reaches ``cover_floor`` days.

    Ceiling, never rounding: 4.9 days of red cells needs the unit
    that takes it to 5.0, and a fractional unit cannot be appealed
    for, transferred, or issued.
    """
    shortfall = ceil(cover_floor * daily_use) - available_units
    return max(0, shortfall)

